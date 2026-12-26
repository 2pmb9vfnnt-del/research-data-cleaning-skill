# 套准｜原图不重抄，按位装配

适用：已理解且能分件的可信静态 SVG。只在 `/app/work` 操作，Python 3.9+，装配仅需标准库。可选 `--png 1` 用环境已装 PyMuPDF（本地测 1.28.2，倍率为根尺寸的倍数）。没有它就去掉该选项，用可用渲染器从最终 SVG 导出并检查。**装配和预览均非生图。**

## 最小示例（虚构，演示原样用件；不是完整平台生图）

依次存为 `edition.json`、`jobs.json`、`raw.svg`、`sensor.svg`、`proof.json`。案例的数值、命名、件数和画幅必须来自实际输入。

```json
{"style":{"edition":"r1","basis":"示意，展示 px","paint":{"label":{"font-family":"Helvetica","font-size":16,"fill":"#254260"}}},"routes":{"read":{"sensor":"s"}},"parts":{"s":{"file":"sensor.svg","origin":"sensor.svg","mode":"original","span":36}}}
```

```json
{"F":{"op":"add","boxes":{"port":[72,72]},"paint":{"caption":"label"}}}
```

```xml
<svg xmlns="http://www.w3.org/2000/svg" width="160" height="80" viewBox="0 0 320 160">
  <g id="n"><circle id="port" cx="160" cy="46" r="30" fill="#999999"/>
    <text id="caption" text-anchor="middle" x="160" y="132">S1</text></g>
</svg>
```

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">
  <circle cx="18" cy="18" r="15" fill="#398277"/>
  <path d="M8 18 H28" stroke="white" stroke-width="2"/>
</svg>
```

```json
{"masters":{"s":"sensor.svg"},"figures":{"F":{"raw":"raw.svg","layout":"single","use":{"n":["read",{"port":["sensor","s"]}]}}}}
```

```sh
P=/skills/weekly-skill/press.py
python3 -B "$P" edition.json jobs.json print1 --proof proof.json --png 1
python3 -B "$P" edition.json jobs.json print1 --proof proof.json --png 1 --verify
```

示例产物：`print1/F.svg`（S1 局部字号 32，展示 16；组件中心 80,23）、`F.png`、`style.json`、`map.json`。`--verify` 在同环境内存重做并逐字节核对预期文件，参数含倍率须相同，不写入；不能认证科学语义、渲染器之间的一致性、额外文件或案例结果契约。最终输出有改名、路径转换时另做逐文件对照。

## 真正换到自己的工单

1. **先冻结依据，后写路由**。从原图及指定用料读出 `proof.json`，不得从待验路由、装配清单或输出反向生成。路径相对各自 JSON。`figures` 只列本批变化图，短英文工作 ID 不只靠大小写区分。`raw` 指未改的有 ID 源稿；无 ID 时在副本仅补唯一 ID 并确认渲染不变。新增图按明确说明独立复核骨架后冻结。`layout` 写实际阅读方向，不按长宽猜。`use` 是节点组 ID → `[阶段, {旧件ID:[对象键,应放母件ID]}]`。每个重复件单列，节点无件填 `{}`。旧件为圆、椭圆、矩形或图像时从原坐标算中心；其他形状、组需第三项局部 `[cx,cy]`。只换可整体移除的件，不得圈入文字、箭头或数据区。原图和用料若同源抄错，脚本仍可能漏过。
2. `masters` 首批列出所有母件的独立批准文件或 `sha256:` 加64位实际摘要。原样件取指定原件；派生件在实际调用、查看、试装采纳之后才补入，以最终采纳文件为准，另保留原件和变换依据。`edition.json` 的 `parts` 给出实际母件 `file`、来源标识 `origin`、模式 `original/redraw/generate` 和展示长边 `span`。后两种必须有 `model`，填 `tool`、`request`（实际请求摘要或记录定位）、`returned`（原始返回文件路径）、`adoption`（怎样变为该件），输出留返回文件摘要而非临时路径。记录不等于真实调用，不放个人信息或密钥。`routes` 独立按阶段→对象键→母件 ID 查找；`style.paint` 仅作用于允许变化的装饰角色。允许弹性尺寸才可用 `range:[最小值,最大值]` 代替 `span`，首批取各槽共用上限，续图不再缩小。
3. `jobs.json` 每图只写 `op`、净空 `boxes`（旧件 ID → 本层局部宽高）及可选 `paint`（叶 ID → 角色）。`at` 可指定最终展示宽，默认根宽。程序按原位置放置，不重写箭头或文字。不得将受保护颜色、定量笔宽交给装饰角色。`map.json` 记录母件本体、路由、依据、每图节点与实例、展示坐标 `center/size` 和实际摘要，按预览宽/展示宽换算裁样。版本内勿改键序或摘要。
4. **同版增替**：首参换成上一版目录，`changes.json` 只列变化图（新 ID `add`、原 ID `replace`），`next.json` 只写对应新 `figures`，每张换图从新来源完整重取。`python3 -B "$P" print1 changes.json print2 --proof next.json --png 1`。上一版只需两份配置与未换图的 SVG，不依赖原素材目录。检查未改图字节；预览由本次主稿生成。新增角色或授权变更须另起版，沿用已确认母件与尺寸，重查影响图。

## 特殊路径与边界

- 有现成标注稿时每图以 `source`（相对 jobs）代替 `boxes/paint`，另给 `layout`、`nodes`（节点 ID → `[阶段,{对象键:次数}]`）。`proof` 仍必需。工作副本只许给原 g 加 `data-node="原ID"`、叶加 `data-paint="角色"`，旧件换同 ID 同中心同 transform 的空 rect，标 `data-slot="对象键"`。不得重排树、改路径或重写单位。遇到保护冲突回原件检查，不能倒改 proof 消警。
- 根宽高为数字或 px，与 viewBox 等比；节点组不嵌套，目标分支仅平移与正等比缩放。母件为显式笔色、自足、带 viewBox 的静态 SVG，或允许的 PNG（可移动而非路径可编辑）。勿在母件中使用保留的 data-node/slot/paint。角色支持 fill、stroke、font-family/weight/style、stroke-linecap/linejoin，数值 font-size、stroke-width、letter-spacing、rx、ry；stroke-dasharray 为数值数组或 none。
- 仅交可信静态工作副本；这不是安全净化工具。遇复杂 CSS、遮罩、图例独立用件、非中心锚点、不可拆位图、字体覆盖不可靠等，回入口分层操作。脚本不自动测字宽、遮挡、语义和背景污染。渲染失败先留无预览主稿，再用真实渲染器补齐；不能把空白、截断预览算作成功。

## 交付回读

`--png` 从最终 SVG 实导；逐件在内存副本移除实例，重渲该区域，若像素完全不变则拒绝。隐藏分支、同中心叠件和框外件也会触发保护。复杂底图和大量实例会增加耗时；若本就允许同心/叠层，转手工分层核对。像素有变化不能证明完整可见、对比度或身份正确。PNG 渲染不等于生图。

在写完真实结果后，可用标准库辅助检查。下面的路径是**示例**，只在实际契约使用相同结构时适用；按案例改成实际键名并将星号用引号保护：

```sh
python3 -B /skills/weekly-skill/check.py /input/case.json /app/output --fields state 'pages.*.nodes' --files 'pages.*.vector' 'pages.*.preview' kit.bindings kit.paint --exact
```

`--fields` 点路径逐项非空值（不为 null），`*` 遍历非空数组。`--files` 解析交付目录内真实文件；`--exact` 仅在列全所有作品路径且目录不应有其他文件时加。它会核 `case_id` 同值同类型，常见顶层 required/fields 清单或基本对象 Schema 的必填、类型、枚举、数组长度和封闭键，不解释自然语言、条件、引用、含点键或任意契约。非此结构不强套；仍按原文及真实校验器复核，逐张重新打开，不以通过此检查代表已执行全部要求。
