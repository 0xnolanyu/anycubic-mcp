---
name: kx-print-pipeline
user-invocable: true
description: KX（Anycubic Kobra X）多色打印全流程经验：Orca 切片策略（逐层/逐件/分板决策树）、逐件模式 150mm 间距规则、首层散点图+T序列双验证、发送五查防呆、slots 基数、API 链路等实机验证教训。当任务涉及 KX/Anycubic 多色打印、Orca MCP 切片、发送 G-code 到打印机、排查打印事故时使用。
---

## 逐件模式撞件事故（11-13 南瓜灯实机教训）
菱形四角布局（中心距 140mm）Orca 校验放行，但实际撞了：**打印头组件横向半径 ~65mm（clearance_radius）**，主体 48mm 高先打完，后打的组合体（Z≤26.5mm）打印时 X 杆在 Z+30≈30-56mm 高度横扫，主体-组合体**边缘距只有 62mm < 65 → 杆扫掉主体上部几层（位移）**。
- 自检标准（代替"中心距 150"旧经验）：**后打件的全部喷嘴轨迹点，到先打高件 bbox 的最小距离必须 > 65mm+余量（建议 ≥80mm）**。判定脚本：G-code 里后打工具的全部挤出点算 bbox 点距。
- 真正的安全序：**最高件最后打**（其后打件少），或保证 3D 边缘距离。
- Y 挪 7mm（组合体 200,200→200,207）即达 111.9mm 距离——微小移动大效果，先算距离再重切。

## 发送前人工确认门（m16135）
队列任务五查+槽色核对全过后置 **ready_confirm**，不自动发送；等用户明确说「确认/发送」才调用 `kx_queue_confirm(qid)` 真发。半点轮询 prompt 已同步：ready_confirm 必须通知用户，绝不自行确认。


# KX（Anycubic Kobra X）打印全流程实战经验

适用：Anycubic Kobra X + ACE 四色 + Orca MCP（MaxEllis 定制版 2.5，127.0.0.1:13130）+ anycubic-mcp（云端直传）。以下结论经 2026-11-11~13 旋风豌豆/魅惑菇/沥水篮/毁灭菇系列实机验证。

## 工具链与路径

- Orca MCP driver：`E:\workspaces\dsh\3d打印\_tmp3d\orca_mcp_driver.js`（读 JSON steps；NODE_PATH=C:\Users\Administrator\.dsh\profiles\desktop\node_modules）
- 发送 MCP：`anycubic-mcp`（printer_status / send_print_job / verify_gcode / queue_*）
- 摆盘防重叠：`E:\workspaces\dsh\3d打印\脚本\orca_layout.py`（check/fix/move）
- G-code 源目录：C:\Users\Administrator\.orcaslicer-mcp\gcode\（save_gcode 固定写这里，再复制到工作区）


### 切片警告门（必执行）
切片完成后**必须**调 MCP `get_slice_warnings` 拉取 Orca 全部警告/错误，逐条处理完才算完成：
- slice 失败（如「对象太近会碰撞」）：必须消除（调布局/参数重切）或给出量化安全证据（G-code 轨迹点距离验证）并**向用户列出警告+依据，用户同意后才可绕过**——禁止静默放宽 extruder_clearance_radius 绕过后不告知。
- slice 成功但有警告：逐条定性。无害可放行（如 bed_temperature_too_high 对开放机箱、not_generate_timelapse），但要在交付说明里列出；level>=3 或 error 级必须消除。
- `out_of_date: true` 的结果不能引用，须重切后再拉警告。
- 原则：Orca 的提示=前人踩坑经验，宁可误报不可漏报；绕过必须有量化证据+用户知情。

## 切片参数（KX 预设必改项）

- 预设「Anycubic Kobra X 0.4 nozzle」+「0.16/0.20mm」工艺：默认速度超流量上限（check_profile_physics 报 flow_ceiling fail）。降速表：gap_infill/sparse_infill/internal_solid_infill=170、inner_wall=180、outer_wall/top_surface=140、initial_layer=45。
- 默认墙 2 → 重要件改 3；支撑 enable_support=1、threshold_angle=30、tree(auto)。
- KX 固件宏：开头 `G9111 bedTemp=60 extruderTemp=215/220`；切片必须用 Orca 2.5 + 导入的官方 KX 预设（gcode_flavor=klipper），别用泛用 Marlin 配置。

## 多色分板策略（核心决策树）

1. **逐层模式（by layer）**：所有件同板逐层换色。换料次数≈层内跨色次数×层数（曾 267 次/2h31m/40.8g）。适合件都矮、颜色穿插。
2. **逐件模式（by object）**：`print_sequence="by object"`，打完一件换料再打下一件。实测 267→2 次换料、省 53 分钟+14.5g、无擦料塔（与塔互斥）。适合件数≤4 且能拉开间距。
3. **分板单色**：每板一色零换料。适合颜色数≤槽位数且件允许分组。
- 混色残留缓解：换色顺序安排**同色系相邻**（青→黄绿→黄 几乎无残留）。
- 上机前必算：换料次数 = G-code 独立 T 切换数 - 1（首 T 是初始装料）。

## 逐件模式摆盘规则（血泪教训）

- **间距 150mm+ 对角摆**：Orca 碰撞校验口径比 extruder_clearance_radius=65 严格（疑似 2×65=130 膨胀口径），90mm 净空仍报「组合体太高，会发生碰撞」。
- **先矮后高**：矮于 30mm（height_to_rod）的件不挡喷嘴组件横移；两个高件摆最远对角。Orca 自动排序通常已最优。
- 参考摆法：三件 = 左下（最高）/右上（次高）/左上（最矮），各占一角。

## 交付前双验证（必做，已有工具）

0. **排板完成必发编辑视图截图给用户（用户明令 m15886）**：`render_plate(view=editor, frame=plate, angle=iso)` → base64 解码存 `_tmp3d\<名>_plate_iso.png` → present 给用户；再投 101 litellm deepseek-v4.1-flash 复核（首行 true/false：互不重叠且在板内）。注意渲染显示色是软件默认色非实际料色，须向用户说明。
1. **verify_gcode**（anycubic-mcp 内置）：首层散点聚类 + 工具同区互渗检测（≥50% 互渗率判重叠；擦料塔是多工具共用区不会误报）。糊板事故文件 ok=False，好版 ok=True，4 真样本验证。
2. **T 序列统计**：verify_gcode 返回 t_sequence + tool_changes，对照预期色→槽映射。
3. `move_object_to_plate` 只改板归属**不重排 XY**——移板后必跑 orca_layout check 或 verify_gcode（曾因此糊板报废）。
4. `check_placement` 用世界坐标判 fits（不扣板 origin 312 偏移），小床误报可忽略，以切片成功为准。

## 换料对齐与槽位防呆（南瓜灯事故后新增，必守）
- **云端槽色直读**（getPrinters 破解后新增）：`/work/printer/getPrinters` 返回 data[0].color 前4槽 RGB（-2,-2,-2=空）。kx_rack() 工具直读；_slot_map 优先云端真色回退台账；kx_send(expect={槽号:期望hex}) 发送前色距>150 拦截（stage=rack_colour）。
- **料架台账** `脚本/kx_rack.json`：槽号→颜色名+hex，用户每次换料口述后立即更新。
- **slots 顺序语义**：库把 mapping 按槽号排序后关联 T0..Tn，**T(i) ↔ sorted(slots)[i]**，传乱序无效（南瓜灯 [3,0]≡[0,3] 事故实锤）。_start 已自动 sort，kx_send 回执带 slot_map「T0 -> 槽1(橙黄)」。
- **Orca 显示色对齐**：切完后 set_config filament_colour=台账 hex（分号分隔），使 Orca 截图显示=真实料架颜色，用户可人工核对。send 前把 slot_map 与截图一起给用户。

## 发送五查（anycubic-mcp 已内置，缺一不可）

send_print_job 自动执行：①is_printing==1（1=空闲待命，2=忙碌）②视觉清盘（Agora 截帧→litellm deepseek-v4.1-flash，true/false 严格协议：首行只回小写 true/false）③历史查重（同名 finished→拒；stoped→放行=需重打）④耗材映射（**slots 1 基**为公共接口语义；API 0 基转换只在 _slots_to0 内部发生）⑤上传链路 lockStorageSpace→PUT preSignUrl→newUploadFile→5×3s 重试避开 No slicer found→sendOrder。

- **dry_run=True**：跑全部检查返回检查单，不上传不实发——给用户过目后再 dry_run=False。
- 云端有忙时防呆（Device busy, operation unavailable），但客户端五查仍是第一道闸。
- 开打不可逆：除非用户已明确说「发」，先 dry_run。

## 已知坑速查

- slots 基数混乱是两场事故根源：人类说"槽1红"是 1 基，Anycubic API 是 0 基——公共接口统一 1 基，返回 slot_map 实际映射表。
- 重复开打事故（11-13）：把重叠事故记错板次+没查 print_history 就重发。教训：开打前必查历史第一条（dup_check 已内置）。
- ps1 脚本必须纯 ASCII（PowerShell 5.1 ANSI 坑）；python 命令行路径用正斜杠。
- dsh-ops exec-tree 损坏（并发 bug）：job_kill 全部自建 job → `node dsh-ops.mjs cache reclaim --kind exec-tree --all-hosts-stopped --yes`。
- 视觉模型：qwen2.5vl:3b 描述性幻觉严重（弃用）；用 litellm deepseek-v4.1-flash。摄像头色彩失真（红→蓝）——只判有无，不判颜色。
- 打印中勿切 LAN 模式（断云+断任务）；U 盘只认 .gcode、英文数字名、目录≤2 层。

## 塔与件碰撞检查（每次带塔切片必做，勿等用户提醒）
- 塔的真实范围 ≠ 配置里的 wipe_tower_x：从 G-code `;TYPE:Prime` 段提取塔实际 X/Y bbox 与最高 Z（prime_tower_width 默认 30mm，实际占地常达 40×45mm）。
- 判据：**最后打的件**（或任何与塔同高/更高的件）距塔边缘欧氏距离 ≥65mm（喷嘴组件扫掠半径），建议 ≥80mm；塔高通常=最高换料件高度。
- 同时复查高件对：后打件全部轨迹点到先打高件（>30mm）bbox 的欧氏距离 >65mm（L∞ 口径会漏判，南瓜灯 62mm 撞件实证）。
- Orca 自动摆塔不做件距校验，塔位贴件时用 transform_object 挪件（挪矮件/最后打的件，别动先打高件）。
- 示例脚本（塔 bbox + 件距 + 高件对间距三合一）：见本 skill 仓库 verify 脚本的 tower_check 模式。

## 发送前四项强制报告（用户 m19391 定死）

每次调整建模文件、每次打印发送之前，必须向用户报告以下四项，缺一不可：

1. **逐件/逐层 + 料塔**：print_sequence 实测值（以 G-code 对象标记块状验证为准，不信切片器显示）+ 是否有擦料塔（;TYPE:Prime 段实测）
2. **碰撞检查结果**：两两边缘距（高件对 >65mm 安全线）、塔与最后打件距离（>65mm）、by object 回退检查（旧 Bambu 工程碰撞失败会静默回退逐层！对象标记必须块状非交替）
3. **颜色映射表**：每件 → T 指令 → 槽位 → 实物卷色（单工具文件恒槽1；多色 T=槽号-1；云端槽色是记录值，以用户口述/目视为准）
4. **分板策略**：每板几件几色、换料次数、预计时间/耗材

未报全四项不得发送。

## 首层附着检查（第七查，2026-11-16 山竹绿叶粘头事故固化）
- 事故：星形叶首层覆盖 9% 细臂 + no_brim → 103 层被撬起粘头。黑件 37% 实心块同板稳过=对比铁证。
- 判据（verify_first_layer_anchoring 第三版，按件独立检查其起始层）：brim>0 → PASS；body<=2 且 sup>=50 → WARN（弧底小件=支撑锚定，如眼球）；body>20 且 sup>=body×3 且 sup>=200 → WARN（弧壳宽边+支撑网主导，如山竹红身）；brim=0 且 body<100 → BLOCK（细臂裸打，不可 force）。
- 物理依据：body>20=壳边是宽连续线（支撑网格可锚定）；body 稀疏点状细臂支撑救不了（绿叶事故实证：当年 body=10 且有支撑照样剥落）。
- 细臂/星形/辐条/圆环件切片必加：brim_type=outer_only + brim_width=8（注意合法值是 outer_only，不是 outer_brim）。
- brim 对纯支撑首层不生成（brim 依附模型轮廓，弧底全支撑件 auto 判不需要）——这类件靠支撑网锚定。
- 单件工程的对象工具号不重编号（extruder=4 切出来就是 T3，发送 slots 按 T 序传 0 基索引即可）。
- 回测：事故板 BLOCK 精准命中绿件；南瓜灯/旋风豌豆/魅惑菇/沥水篮全 PASS 零误杀；红身/眼球 WARN 放行。

## Bambu 工程 by object 六连败与 add_plate 破局（2026-11-17 裂瓣花固化）
- 症状：Bambu 工程去脚本副本 open_project 后，set_config 主包/单包、apply_and_slice、工程注入（重打包 config print_sequence）、间距重摆、print 预设切换——**全部无效，切片永远逐层**（判据：T 事件 47-48 次 vs by-object 应为换色数；首层多件同印；对象标记交替 89 次）。
- 根因：**原 Bambu 工程的旧打印板带锁死的板级 by-layer 配置，全局 set_config 被板级覆盖**。
- 破局：`add_plate` 新建一块干净板 → move_object_to_plate 把件搬进去 → 全局 by object 直通生效（第八次实验证实）。
- 判别法：切完 grep T 事件计数——by-object 板 T 事件=换色次数（N 色 N-1 次左右），逐层板 T 事件=每层换色累计（几十次）。
- 关联坑：new_project+load_model 路线在该批 STL 上有「正在对网格切片」卡 5% 死锁暗病（6 实例全卡）；open_project 旧板是稳妥路线但 by object 必须 add_plate。
- move 到不存在的板静默失败（unknown_plate 在 driver 批里不报错）——move 后必须 list_objects 复核板归属。

## Orca 重启后 token 全流程（Next 2.0.0.6）
- Next 重启后云 C++ 模块不自启（cloud_sdk_cpp 日志 0 字节）——请用户点开工作台/云文件页激活，再 memscan。
- memscan 正则长度上限要 >1300（论坛 RS256 token 1265 会混入）；真会话 token 是 236 长度 ['jwt','xtoken'] 那个。
- 双 token 文件必须同步写同一个 236：_tmp3d/anycubic_session_token.txt（自研 _api）与 _tmp3d/anycubic_token.txt（库上传链路）——只写一个分别报「登录信息失效」或「Authentication failed」。
- 对象 id 每次新建工程递增，猜 id 必 unknown_object——先 list_objects。

## 101 上的图转网格资源（2026-11-19 实测）

- 主机 `<user>@<vlm-host>`（hostname `server-01`），RTX 3090 24G。
- **ComfyUI 已常驻**：docker 容器 `comfyui-hunyuan`（镜像 `comfyui-hunyuan:v0.44.0-2mv-shape`），端口 **8188**，API base `http://<vlm-host>:8188`。
- **Hunyuan3D v2 多视图已跑通**：自定义节点 `ComfyUI-Hunyuan3DWrapper`（`Hy3DModelLoader` / `Hy3DGenerateMeshMultiView` / `Hy3DVAEDecode` / `Hy3DPostprocessMesh` / `Hy3DExportMesh` / `Preview3D`），权重 `models/diffusion_models/hunyuan3d-dit-v2-mv/model.fp16.safetensors`（VAE 从 loader 输出槽 1 取，不需单独 VAE 文件）。
- 历史任务 7 条全 success，产物在容器 `/opt/comfyui/output/3D/*.glb`（例 `ice_multiview_00001_.glb`、`enter3_mv_00001_.glb`）。
- **可直接复用的工作流模板**：`06_脚本/comfy_hunyuan3d_mv_workflow.json`（API 格式 9 节点：3 张 LoadImage(front/left/back) → 多视图 DiT → VAE 解码(octree 380, mc_level 0.0, box_v 1.01) → 后处理(去浮点/去退化面/面数上限 50000) → 导出 GLB）。
- 提交方式：`POST http://<vlm-host>:8188/prompt` body `{"prompt": <模板>}`（图片需先 `POST /upload/image` 到容器 input）；轮询 `/history/{prompt_id}`，`outputs.<node>.result[0]` 即 GLB 相对路径，用 `/view?filename=...&subfolder=3D&type=output` 下载。
- 另有内置 **Trellis2** 节点（`Trellis2ShapeStage` 等）但**无对应权重**，暂不可用。
- 定位：Hunyuan3D 产出是**单一整体网格**（无水密保证、无颜色分区）→ 打印前仍需 `blender_import` + `blender_validate_scene(profile=3d-print)` → STL → 切片；多色仍要自己拆件（这是 spec/手工那一步，Hunyuan3D 不管）。

## 件↔颜色↔料槽：机械对齐（11-19 笑脸/花瓣颜色对调事故后固化）

**事故**：原始工程 6 色 `1 #161616 黑 / 2 #DCF478 黄 / 3 #DCDCDC 银 / 4 #F72323 红 / 5 #00FF00 绿 / 6 #FF8000 橘黄`。
`原始向日葵01.stl_5`（21mm 笑脸）ext 6 = **橘黄**，`原始向日葵01.stl_8`（44mm 花瓣）ext 2 = **黄**。
我拿**改过的** `sf_redo2.3mf`（stl_5=ext2 / stl_8=ext1）里的编号去翻**原始工程**的色表 → 两套「几号=什么色」串表 → 笑脸打成黄、花瓣备成橘黄，一件 56 分钟白打。

**铁律**：颜色的唯一权威来源是**原始 3mf 工程的元数据**，一处解释、全程查表：
- `Metadata/model_settings.config`：每个 object/part 的 `extruder` 编号
- `Metadata/project_settings.config`：`filament_colour` 数组（编号 → hex）
不再在别处重新翻译编号；改过的工程（重排/换板）只能当**几何**来源。

**工具（`06_脚本/`）**：
```bash
# 1) 出表：件名 → ext → hex（权威）
python colour_map.py --3mf "00_待打印/原始向日葵01+-+副本.3mf"

# 2) 单件单色重切（几何可来自别的工程，颜色必须来自原始工程；切完自动写 sidecar + 自检）
python reslice_colour.py --3mf "00_待打印/原始向日葵01+-+副本.3mf"     --geom "_tmp3d/sf_redo2.3mf" --object 原始向日葵01.stl_5 --hex "#FF8000" --slot 0     --out "00_待打印/XXX.gcode"

# 3) 发送前核对（kx_send 第八查自动跑同一函数，不通过直接拒发、不可 force）
python colour_map.py --gate X.gcode --slots 0

# 4) 换料后声明真实槽色（云端 rack 色是元数据，换料后不同步，别信）
python colour_map.py --declare "1=#FF8000,2=#DCF478"
```
三道核对：**A 件名在表里 / B 该件的 T 号 → header `filament_colour[T]` == 表 hex / C `slots[i]` 槽实际色 == 该 T 的 hex**。
sidecar `<gcode>.colourmap.json` 是必需的一环：没有它只能核对 C，件↔色这一步是瞎的（实测无 sidecar 时两份错件都 PASS）。

**Send-time gate 已挂进 `kx_mcp_server.py` 的 `kx_send`**：第八查 `stage="colour_align"`，正常 `applied` 前拒发；
`colour_map.py` 缺失也拒发（没有对齐能力等于没有保护）。

**Orca 侧配套事实**：
- `PUT /config` 的 per-filament 键（`nozzle_temperature` / `hot_plate_temp` 等）**只能传单值**（如 `"205"`），传 `"205,205,205,205"` 报 `per_filament_length_mismatch` 整调用被拒；`GET /config` 返回的是跨槽合并值，别照抄回去。
- 打开自带脚本的原始工程会被 Remote API 策略拦：`{"error":"blocked_by_remote_api_policy","keys":["machine_start_gcode",...]}`（422）。绕法：几何用 `--geom _tmp3d/sf_redo2.3mf`（该工程存的是同一批网格），颜色仍从原始工程读盘解析——解压读元数据不需要打开。
- `initial_layer_print_height` 建议 0.2（0.45 会把首层压得太厚）。

## 换料横梁 33mm 红线（11-21 大哥撞机事故固化，安全红线不可 force）

**事故**：同一板上 `1.stl_1`(73.6mm) 先打、`1.stl_2`(37.5mm) 后打。打第二件时喷嘴降到 z≈0.4，但热端/风扇罩顶部仍在 **约 33mm** 高度；横移过床时**剐掉了桌上 73.6mm 那件**。件距 67.8mm 完全够（不是间距问题），是**高度穿透**。

**铁律**：`extruder_clearance_height_to_rod = 30mm`（换料时横梁扫过的净空带）**不可为了"让板子过检查"而调大**。
- 我犯过的错：把用户「Kobra X 是床移动式、上方无龙门」的判断当成事实，把 Orca 这一项从 30 改 200，**同时**把检查侧 `print_gate.CLEAR_HEIGHT_TO_ROD` 也改成 200 —— 等于把两道保险一起拆掉，事故就发生了。
- 11-21 之前 12 小时，幽暮投手 50.8mm 绿件之所以安全，正是因为它**排在最后**；同一条规则当天验证过、又被我主动放宽。

**判据（检查侧，`print_gate.py` 四项之一）**：作业里凡是 >30mm 的件，**必须是非最后一个对象**，否则 `FAIL [碰撞] 第 N 件 X 高 H>30mm，后面还有件` → REFUSE。
**切片侧**：Orca 的 `extruder_clearance_height_to_rod` 保持预设 30mm；切片报「XXX太高，会发生碰撞」就是它在保护你，别压。

**做不到就拆单**：件顺序 = `Metadata/model_settings.config` 里对象定义顺序，**API 改不了**（改 `3D/3dmodel.model` 的 `<build>` 顺序 Orca 无视；改 model_settings 块顺序会把文件改坏 → open 404）。
- 同一作业里「>33mm 且颜色不同」的件 ≥2 个 → 多色一板在物理上不可能，只能**一色一单**（或按高度分组，最高那个独占一单）。
- 只有一个高件时：把它排到该作业最后一件即可（对象顺序天然靠后）。

## 同一种料拆多个 T 号（`--ext-size`，绕过 switch 检查假阳性）

`anycubic-mcp` 的 `gcode_verify.verify_switch_safety` 里 `tool_bbox` **按工具号聚合**：同一物理料的两件若都用 T0，则「起点件」bbox 会把**还没打的高件**也算进来 → 换料时误报 `起点件顶36mm>横梁33`（实测 2b 板被误拦，那时床上只有 5.16mm）。
解法：同一种料允许占多个 T 号，`slice_model.py --ext-size "43.1x35.1:3"`（按 `size_mm` 匹配对象，单独 `set_extruder`）把高件放到 T2、矮件留 T0 → 检查按单件 bbox 判定，PASS。
代价：gcode 里多一次 T 切换（同一颜色也算换料，会走一次换料流程），所以只在**必须绕过假阳性**时用。

## 视觉预检把「地面黄胶带」当床上异物（误报处理）

11-22 连发黄件被 precheck 拦：`视觉检查发现床面有物品: false … 灰色平台上存在一条醒目的黄色长条状物体`。抓帧人工看：那是**床边地面上的黄色警示胶带**＋床脚一颗白点，床面是空的。
处理流程：① 自己 `_cpp_frame()` 抓帧并**真的看图**；② 确认床空后 `kx_send(..., force_clean=True, skip_vision=True)` 放行（回执 `precheck: "force_clean 跳过"`）；③ 在交付说明里写清「视觉误报，人工已核对」。
不要因为误报就把 `force_clean` 当默认——它是绕过安全门的开关。

## 取云端 token 三步（memscan，每次 10001 都能救回来）

1. **拉起客户端**（沙箱里 `Start-Process` 会被回收，必须 WMI）：
   `powershell -NoProfile -Command "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = '\"D:\application\AnycubicSlicerNext\AnycubicSlicerNext.exe\"'; CurrentDirectory = 'D:\application\AnycubicSlicerNext' }"`
   → 拿 pid。
2. **扫内存**：`python scripts/scan_token_wide.py <pid>`（ASCII + UTF-16LE 双扫；**必须带 `argtypes/restype`**，否则 `VirtualQueryEx` 返回 48 但 MBI 全垃圾、表现为「0 heaps」；`OpenProcess` 权限用 `0x10|0x043A`，`0x10|0x0400` 报 err 87）。输出 `token_wide_<pid>.json`。
3. **验+写**：取 **236 长度**那条 → `requests.get(k.BASE + "/work/printer/printersStatus?printer_ids=<id>", headers=k._hdr(tok))`，`code==1` 才算有效（`_api()` 不吃 token 参数，必须自己带 `_hdr`）→ **双写** `_tmp3d/anycubic_session_token.txt` 与 `_tmp3d/anycubic_token.txt`。

## 切片侧其它已固化的坑（11-19 ~ 11-22）

- **首切空转**：Orca 打开工程后第一次 `POST /slice` 常返回 `started:true` 但 `slice_result_valid=false`、`GET /gcode` 409 `not_sliced`。**必须重试**（`slice_model.py` 已做 3 轮）。
- **plate 元数据压过 API**：`model_settings.config` 每板自带 `<metadata key="print_sequence" value="by layer"/>`，`PUT /config print_sequence=by object` 会 `applied` 但切片照旧逐层 → 必须在打开前静态改写（`slice_model.patch_plate_sequence`）。
- **extruder 编号 >4 会被钳成 1**：打开前静态改写（`patch_extruders`，注意要**单趟正则替换**，顺序字符串替换会把已改的值再改一次）。
- **耗材槽数会被工程决定**：重开工程后 `presets.filaments` 可能是 7 或 10 条，`filament_colour` **必须给等长数组**（末色补齐），否则首个 PUT 被拒、整调用不生效（gcode 头还是原工程参数）；`nozzle_temperature`/`hot_plate_temp` 只能单值。
- **保留对象用尺寸不用号**：`--keep-size "57.9x65.7,47.8x45.7"`（`size_mm` 容差 0.6）。用 extruder 号判定会因改号而误删/误留。
- **货架排版 gap 必须 80mm**：60mm 会被 Orca 判「离其它对象太近」直接 422。`PACK_GAP` 环境变量可调。
- **逐件最高 Z 只能按挤出移动算**：见 Z 就记会把空驶抬升算成件高（74mm 矮件误报 74）。`print_gate.py` 用 `z_last` + 只在带 `E` 的移动时更新 `zmax`。
- **`EXCLUDE_OBJECT_START` 在逐件模式下每层每件都出现**，按「首次出现」去重才是真打印顺序；`EXCLUDE_OBJECT_END` 行**没有前导分号**，匹配要 `re.match(r";?EXCLUDE_OBJECT_END")`。

## 扫床路径（2026-11-22 撞机事故固化，第六项 + 第十查）

- gcode 里**没有 G28**：归零/归位由固件与云端 `G9111` 负责，第一条移动就是 `G1 X.. Y..` 且 Z 仍是 0.2
  → 归位后喷嘴**贴着床面直奔件起点**，床上任何残留都会被剐。
- `print_gate.py` 第六项 `parse_sweep()` 输出：起点段次数/XY 覆盖/最低 Z、收尾停放段长度与 Z、`requires_empty_bed`。
  收尾段在低于件高的 Z 上走 >5mm → FAIL。
- `kx_send` 第十查：`requires_empty_bed=True` 时，`force_clean`/`skip_vision` 必须配 `clean_confirmed="人工确认床空 时间"`，
  否则 `stage=clean_unconfirmed` 拒发——不允许再靠"我看帧觉得空"绕过。
- **上一单的件留在床上就别发下一单**：45.8mm 蓝件留在床上发白件，开工即剐。

## 工具号(T)与单色件（2026-11-24 事故）

- **gcode 的 `T n` 由 3mf 对象的 `extruder` 决定**，不是切片参数。`kx_send` 的 `slots` 是按 **T0、T1…** 顺序映射的。
- 若单色件 gcode 里是 `T3`/`T6`（例如原工程有 7 个 filament），而 `slots=[3]` 只定义了 T0→槽4：
  机器会跑满全程、云端记 100%，**但不出一根丝**。
- 铁律：**发前 `grep -n "^T[0-9]" <gcode>`** —— 单色件必须只有 `T0`；多色件必须是连续 T0..Tn 且与 slots 长度一致。
- 单色件修法：`python scripts/_patch_single.py <src.3mf> <dst.3mf> <hex>`（extruder 全压 1 + filament 压单值）
  → `python scripts/slice_job.py ...` 重切 → 校验 `T=['0']`。
- 若改到 T0 后**仍不出件**：不要再怀疑 gcode，改为查实体送料 → 面板「单通道出料 50mm」逐槽测试，
  或把件换到已验证的槽位重发，用「换通道不换文件」定位。
- 拉起 Orca：WMI `Win32_Process Create` 的 CommandLine **只写 exe 绝对路径**（带 `--start /b` 会秒退）。
- `scan_token_wide.py` 的输出是**纯 list**，不是 dict。

## 排布规则（2026-11-30 用户定，已固化进 slice_job.py）

**同色多件 → 一板逐层（by layer），一次打完。** 单色不需要换料，逐层时所有件同步升高，喷嘴始终在当前层高度，
横梁不会低空横扫已打高件 —— 因此「高件必须在最后」这条 by-object 限制对单色逐层不适用，69mm 高件也能和小件同板。

**异色多件 → 逐件（by object）**，且非最后一件高过 ~30mm 就必须拆单（33mm 横梁红线，11-21 撞机事故）。

实现：`06_脚本/slice_job.py` 会自动判断 `len(colors)==1 and len(objects)>1` → `seq="by layer"`，
同时**不再**把 3mf 的 plate 级 `print_sequence` 补丁成 by object（否则元数据会压过 API 设置）；
`print_gate.py` 对「单色 + by layer」放行（降为 WARN），并跳过不适用件间距离/高度顺序核对。

## 工具收尾：用完 Orca 必须关（2026-12-01 用户定）

**切片完成后立刻关闭 OrcaSlicer，不要留着。** 理由：① 它会一直占着 127.0.0.1:13130 与几百 MB 内存；
② 反复 WMI 拉起会双绑定同一端口（曾出过两个实例同时监听 13130，见「关掉重复 Orca」）；
③ 留着会让「现在这台机器上的 Orca 是不是我这次开的」变得不可判断，事故复盘时扯不清。

收尾命令（切片/发送链路结束时执行一次，尤其最后一件发完之后）：

```bash
powershell -NoProfile -Command "Get-Process orca-slicer -ErrorAction SilentlyContinue | Stop-Process -Force"
# 顺带把为取 token 拉起的客户端也关掉（token 已落盘就不用它常驻）
powershell -NoProfile -Command "Get-Process AnycubicSlicerNext -ErrorAction SilentlyContinue | Stop-Process -Force"
```

自查：`tasklist /fi "imagename eq orca-slicer.exe"` 应返回「No tasks are running」；
`curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:13130/api/v1/status -H "X-Api-Token: $ORCA_API_TOKEN"` 应非 200。

## 2026-12-05 石榴A：换料横扫撞高件（碰撞检查的盲区 → 已有模型）

**事故**：`20261204_宝石商石榴A_红棕白4件_逐件`（逐件：红 26.1 → 棕 11.9 → 白 6.6 → 红小 2.8，共 3 次换料）。
红、棕、白打完，第 3 次换料（白 → 红小）时撞上留在床上的 26.1mm 红大件。**用户在开打前就预告了会撞。**
gcode 里的走位不经过红件（件间移动都在 26.52mm 高位）——撞的是**不在 gcode 里的固件换料动作**。

**固件换料逻辑（用户口述，32 个历史档回放核对）**
一件打完 → 床不动（Y 不变）→ X 直接走到机器最左端排丝换料 → 之后才动 Y 去打下一件。

**模型（`print_gate` 第七项 `change_sweep`，`kx_send` 第九查自动带上）**
- 第 i 件打完时喷嘴 Z = 该件顶面 + 0.4（实测 32 个档全部如此）。
- 横扫线 = 从该件末位置沿 Y 不变向左。线上（Y 向外扩 `SWEEP_BAND_R`=20mm）**更早打好的件**，`件高 > Z + SWEEP_MARGIN(1mm)` 即判撞。
- 命中 → REFUSE，并自动枚举「位置不动、只换打印顺序」的可行顺序（换料次数最少优先，≤8 件全枚举）。
- `python print_gate.py <g> --slots … --sweep-lift <mm>` / `kx_send(..., sweep_lift=<mm>)`：仅当用户明确确认
  「固件横扫前会先抬升多少」时才传；只放行加这段抬升后净空够的件，并写进 `five_warns`。**默认 0，不要自己填。**
- 环境变量：`PRINT_GATE_SWEEP_R`（默认 20）、`PRINT_GATE_SWEEP_MARGIN`（默认 1.0）。
- 30mm 顺序线（`CLEAR_HEIGHT_TO_ROD`）只管横梁，**不是**「30mm 以下可以先打」的许可。

**排版/排顺序规则（切片前就要满足，别等门禁拦）**
1. 同色件排在一起（少换料），最矮的件放最后（最后一件不产生横扫）。
2. 每次换料的「源件」所在 Y 带（±20mm）上，它**左边**不能有比它高的已打件。高件：放它那条 Y 带的最右边 / 单独一条 Y / 最后打。
3. Orca 对象顺序 API 改不了 → 需要 reorder 时用「删光对象后按 `POST /model` 导入顺序」控制打印顺序
   （12-03 冰晶小菇 `_ice_two.py` 用过）。石榴A 当时没这么做：`红大 → 红小 → 棕 → 白` 这个顺序 2 次换料、零碰撞。
4. 避不开就把高件单独切成单色单，最后打。

**回放验证（`scripts/fc_validate.py` + `scripts/fc_calib.py`，云端 103 条历史里 32 个有结局的多色逐件档）**
- 3 次已知撞机**全部提前判出**：山竹体 一板4色（净空 −17.2，停 33%）、冰晶小菇 四件一板（−23.1，蓝件消失）、石榴A（−19.1）。
- 20 单预测安全且打完；6 单预测安全但中途停（堵料 / 云端掉线 / 秒停，非碰撞）。
- 3 单预测会撞但云端显示打完：毒影菇 平底版（−0.08，擦顶）、杜英投手（扫描线离那件 17.5mm，按外扩 20mm 计入）、
  裂瓣花 板A（−2.48，黑小件正压在线上）→ **未解释**：要么固件有 2.5–17mm 的抬升，要么小件当时被撞歪没人发现。
  已问用户；确认前 `sweep_lift` 保持 0。

**石榴A 我的错**：用户开打前问「第三次换料会不会撞」→ 正确动作是先暂停再论证；有 reorder 手段没用；被质疑时拿「先例」当依据。

**剩余待办**：检查结论分三档（PASS / 有未核对项 / REFUSE）；监视脚本算出每次换料预计时刻并提前提醒；相机拍床面；
切片脚本在切片前就按上面第 1–2 条自动排版+排顺序。

**2026-12-05 追加：颜色门只核「声明色」，核不了实物（石榴B 打成蓝色）**
- B 单（T0 → 槽4）云端声明槽4 = `#FF7F32` 橙，颜色门 PASS；实际打出的是**蓝色**（帧内白板中性、背景橙色料盘为橙，
  不是相机偏色；12-03 同一相机拍槽4 夜光料是淡黄绿）。4 小时后才发现。
- 根因范围：声明与实物不符（橙料盘没接进 4 号通道 / 4 号通道里是蓝料），或机器从别的通道取料 —— 远程无法区分，
  **必须让用户看一眼料仓**。A 单里 槽1 红、槽3 白与声明一致。
- 以后：① 颜色门的 PASS 只代表「云端声明 == 设计色」，回复里要写明这一点；
  ② 开打后尽早抓一帧看首层颜色（相机要能看到件；被打印头挡住时做不到，就提醒用户到机台看一眼）；
  ③ 声明换料后第一单，优先打一个小件试色（如石榴C 红小件 2 分钟那种），再打大件。

## 2026-12-05 追加：相机旧帧会被当成“现在的床面”

- **现象**：21:13 抓成品帧，`_cpp_frame()` 返回的 `cam_cpp.jpg` 还是 18:09:59 的旧图（`kx_cam.exe` 这次拉流 `{"ev":"done","frames":0}`，没写出新文件，但旧文件还在）。
- **危害**：`_precheck` 的视觉核查拿这张旧图做判断 → 3 小时前的空床会被当成现在的空床放行。
- **修复**（`scripts/kx_mcp_server.py::_cpp_frame`，本地 `06_脚本` 同步）：开流前先删旧帧；事后必须是本次新写的文件（mtime ≥ 开流时刻），否则抛 `相机没有返回新帧（…）`。预检随之失败：`视觉核查失败且未确认清盘(is_clean_plate=0)` → 拒发，除非服务器清盘标志为 1，或走 `force_clean+skip_vision+clean_confirmed` 人工凭证。
- **判读**：`frames:0` = 拉流连上但没有视频（夜间/相机被挡），不是网络问题；此时空盘与出料都只能靠人工确认。
- 本单（玉米加农炮 C 棕件）因此**没有视觉验收**，只凭云端 finished 100% + `print_count` 105→106 判定打完。

## 2026-12-06 追加：视觉预检的主路由订阅到期、备用模型只能拦不能放

**现象**：`kx_send` 连续报 `视觉核查失败且未确认清盘(is_clean_plate=0): 'choices'`；带上 `force_clean` 走 `_start()` 也被 `PRECHECK_BLOCKED` 拦。真实原因藏在 HTTP 响应里：主路由 `deepseek-v4.1-flash-ark` 回 400 —— `Your account ... does not have a valid AgentPlan subscription, or your subscription has expired`（火山方舟 CodingPlan 到期），旧代码直接取 `["choices"]` 才抛出 KeyError。

**事实**（101 的 litellm 实测）：
- 可用模型列表里有 `glm-5.3`、`glm-5.3-flash`、`deepseek-chat` 等；`kimi-for-coding`、`k3.1-pro` 的 key 已失效（401/429）。
- GLM 系列必须给 `max_tokens>=1500`，给 120 时推理占满 token，content 为空或一律答 false。
- 6 张已人工判读的帧上：`glm-5.3-flash` 能看出蓝色成品、绿色 brim 细线、两张空床；但会把「喷头旁边的小白片」解释成反光而答 true，同一帧两次结果也会变。`glm-5.3` 更不稳定（空床上凭空报有物、蓝色成品漏判、颜色说错）。
- 提示词写「不是俯视，是从机身前下方斜着拍」并要求「只根据床面上确实能看清的物体下结论，不要猜测」；让它输出 unknown 不可靠——床面只露一条边时它照样下结论。

**规则（已进代码，`scripts/kx_mcp_server.py`）**：
1. `_vision_bed_clear` 依次试 主路由 → `glm-5.3-flash`，`max_tokens=1500`，首行取 true/false/unknown；返回 `votes`、`errors`、`fallback`。
2. `_precheck` 只有 `bed_clear is True` 才算「视觉确认床空」；None（床面不可见 / 没有可用模型）走兜底（清盘标志或人工凭证）。
3. **备用模型的 true 不单独放行**：`fallback=True` 且服务器清盘标志不为 1 时拒发，等人工确认。备用模型说 false 照样拦。
4. 主路由恢复后行为与以前一致（主路由的 true 可单独放行）。

**主路由到期期间怎么发**：用户在对话里明确说「床已清」后，用 `kx_send(..., force_clean=True, skip_vision=True, clean_confirmed="<用户原话+时间>")`；发送前自己抓一帧亲眼看（相机角度不对就明说看不到）。

**相机角度**：摄像头视角会变（有时对着机身上盖、料架，看不到床面）。抓到帧先自己看一眼再下结论；看不到床面就不要写「视觉确认」。

**自测方法**：留几张已判读的帧（空床 / 有成品 / 打印中），改完视觉预检用它们回归；判读结果以文件 mtime 确认是新帧。
