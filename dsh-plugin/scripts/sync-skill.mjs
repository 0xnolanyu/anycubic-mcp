// Copy the repository skill into the bundle. The bundle must carry its own
// copy because npm only packs files inside dsh-plugin/.
//   node scripts/sync-skill.mjs          copy skills/ -> dsh-plugin/skills/
//   node scripts/sync-skill.mjs --check  exit 1 when the copy is out of date
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..', '..');
const src = resolve(root, 'skills');
const dst = resolve(here, '..', 'skills');

function list(dir, base = dir) {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? list(full, base) : [relative(base, full)];
  });
}

if (process.argv.includes('--check')) {
  const a = existsSync(src) ? list(src) : [];
  const b = existsSync(dst) ? list(dst) : [];
  const diffs = [...new Set([...a, ...b])].filter((f) => {
    const fa = join(src, f), fb = join(dst, f);
    return !(existsSync(fa) && existsSync(fb) && readFileSync(fa).equals(readFileSync(fb)));
  });
  if (diffs.length) {
    console.error('dsh-plugin/skills is out of date; run `node scripts/sync-skill.mjs`:\n  ' + diffs.join('\n  '));
    process.exit(1);
  }
  console.log(`dsh-plugin/skills is in sync (${b.length} files)`);
} else {
  rmSync(dst, { recursive: true, force: true });
  mkdirSync(dst, { recursive: true });
  cpSync(src, dst, { recursive: true });
  console.log(`synced ${relative(root, src)} -> ${relative(root, dst)} (${list(dst).length} files)`);
}
