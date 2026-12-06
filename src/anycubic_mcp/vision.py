"""Decide from a camera frame whether the print bed is empty.

Any OpenAI-compatible chat endpoint that accepts images can be used. Several
models may be listed: the first one is the primary model, the others are
fallbacks for when the primary is unavailable. A job is only sent on an
"empty bed" verdict that the *primary* model took part in, because fallback
models were observed calling a small print "reflections".
"""
from __future__ import annotations

import base64
from pathlib import Path

import requests

# Reasoning models spend their token budget thinking before they answer.
MAX_TOKENS = 1500

PROMPT = (
    "This is a 3D printer camera image (not a top view: the camera looks across the "
    "bed from the front-bottom of the frame). Decide whether any object that is not "
    "part of the printer itself is on the print bed. Finished prints, half-finished "
    "prints, test blocks, tools, clamps and leftover filament all count. The print "
    "head, the spool holder, the printer body and things on the floor do not count. "
    "If the print bed is mostly out of view, answer unknown. true = the bed has "
    "nothing foreign on it; false = at least one foreign object is on the bed. "
    "Conclude only from objects you can actually see clearly on the bed; do not "
    "guess. The first line must be exactly one of: true, false, unknown (lowercase). "
    "From the second line on, explain briefly."
)


def parse_verdict(content: str | None) -> tuple[bool | None, str]:
    """Return ``(verdict, explanation)`` for a model reply.

    ``None`` means "cannot tell": the model answered unknown, or the reply does
    not start with a recognised word.
    """
    if not content:
        return None, "empty reply"
    lines = [ln.strip().lower() for ln in str(content).splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    word = first.split()[0].strip(".!:，,。") if first else ""
    verdict = {"true": True, "false": False}.get(word)
    if verdict is None and not word.startswith("unknown"):
        word = f"unparsed ({first[:40]})"
    return verdict, " ".join(str(content).split())[:300]


class VisionChecker:
    """Ask one or more vision models and combine their votes."""

    def __init__(self, base_url: str, models, api_key: str = "", *, timeout: float = 120.0,
                 prompt: str = PROMPT):
        self.base_url = (base_url or "").rstrip("/")
        self.models = [m for m in (models or []) if m]
        self.api_key = api_key or ""
        self.timeout = timeout
        self.prompt = prompt

    @classmethod
    def from_config(cls, cfg: dict) -> "VisionChecker":
        return cls(cfg.get("vision_base_url", ""), cfg.get("vision_models") or [],
                   cfg.get("vision_api_key", ""))

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.models)

    def _ask(self, model: str, b64: str) -> str | None:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": self.prompt},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}},
            ]}],
            "max_tokens": MAX_TOKENS,
            "temperature": 0,
        }
        resp = requests.post(self.base_url + "/chat/completions", json=body,
                             headers=headers, timeout=self.timeout)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
        choices = resp.json().get("choices") or []
        if not choices:
            raise RuntimeError("reply has no choices")
        return ((choices[0].get("message") or {}).get("content")) or None

    def check(self, jpeg) -> dict:
        """Return ``bed_clear`` (True/False/None), ``verdict`` and the votes.

        verdict is TRUE, FALSE, UNKNOWN or UNVERIFIED. ``fallback`` is True when
        the primary model did not answer and the result rests on fallbacks.
        """
        votes: dict[str, bool | None] = {}
        notes: dict[str, str] = {}
        errors: dict[str, str] = {}
        if self.enabled:
            b64 = base64.b64encode(Path(jpeg).read_bytes()).decode("ascii")
            for model in self.models:
                try:
                    votes[model], notes[model] = parse_verdict(self._ask(model, b64))
                except Exception as e:  # transport, quota, auth: record and go on
                    errors[model] = f"{type(e).__name__}: {e}"[:200]
        fallback = bool(self.models) and self.models[0] not in votes
        base = {"votes": votes, "errors": errors, "fallback": fallback}
        if not votes:
            return {**base, "bed_clear": None, "verdict": "UNVERIFIED",
                    "desc": "no vision model answered" if self.enabled else "vision is not configured"}
        values = list(votes.values())
        if any(v is False for v in values):
            bed_clear, verdict = False, "FALSE"
        elif all(v is True for v in values):
            bed_clear, verdict = True, "TRUE"
        else:
            bed_clear, verdict = None, "UNKNOWN"
        desc = " | ".join(f"{m}: {notes[m]}" for m in votes)
        return {**base, "bed_clear": bed_clear, "verdict": verdict, "desc": desc[:600]}
