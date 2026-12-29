# 自动化套件与 CLI 规范

> 配套文档：[软件设计计划书](../软件设计计划书.md) · [技术架构与数据模型](architecture-and-data-model.md) · [串口协议与指令规范](protocol-and-command-spec.md)
>
> **状态：Phase 2 规划，尚未实现。** 当前 CLI 仅提供 `list / monitor / send / doctor / export-commands / gui`；套件引擎、`run / lint / replay / reports` 等均未实现。下文为后续设计参考，不是当前已交付行为的契约。

---

## 1. 设计原则

1. **声明式优先**：能用一个字段表达的，不要求写脚本；常见场景（发指令、等响应、断言、循环、清理）全部内建。
2. **可静态校验**：变量、端口、匹配器、表达式在运行前由 `lint` 检查，错误带行号。
3. **默认安全**：不执行 shell、不写任意文件、不访问网络；危险指令需显式授权。
4. **CI 友好**：稳定的退出码、JUnit 报告、无 GUI 依赖、日志可归档。
5. **可读可 review**：套件是纯文本，字段名用完整单词，示例即文档。

---

## 2. 套件结构

文件扩展名：`.sbsuite.yaml`（也接受 `.yaml`/`.yml`）。

```yaml
name: 温控板回归
version: 1
description: 上电、设温、读温、复位
tags: [smoke, thermal]

variables:
  target_temp: 25
  tolerance: 0.5

secret_vars: []

ports:
  dut:
    match:
      vid: "1A86"
      pid: "7523"
      serial: "T-001"
    baud: 115200
    data_bits: 8
    parity: none
    stop_bits: 1
    flow: none
    encoding: utf-8
    framing: { mode: line, delimiter: "\r\n", strip: true }
    timeout_ms: 500

defaults:
  timeout_ms: 1000
  retries: 0
  retry_delay_ms: 100
  on_failure: abort
  drain_before_send: true

setup:
  - name: 等待就绪
    send: { port: dut, text: "AT\r\n" }
    expect: { port: dut, contains: "OK", timeout_ms: 2000 }

steps:
  - name: 设置目标温度
    send: { port: dut, text: "SET_TEMP ${target_temp}\r\n" }
    expect: { port: dut, equals: "OK", timeout_ms: 800 }

  - name: 读取温度
    send: { port: dut, text: "GET_TEMP\r\n" }
    expect:
      port: dut
      regex: "^TEMP=(-?\\d+\\.\\d+)C$"
      capture: { temp: 1 }
      timeout_ms: 800
    assert:
      - "abs(float(${temp}) - ${target_temp}) <= ${tolerance}"

teardown:
  - send: { port: dut, text: "RESET\r\n" }
  - delay: 200

report:
  formats: [html, junit, json]
  title: 温控板回归
```

### 2.1 顶层字段

| 字段 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `name` | 是 | — | 套件名，报告中展示；建议与文件名一致 |
| `version` | 否 | 1 | 套件格式版本；当前只支持 1 |
| `description` | 否 | — | 一句话说明 |
| `tags` | 否 | [] | 过滤与分组用 |
| `variables` | 否 | {} | 运行变量；值可为标量 |
| `secret_vars` | 否 | [] | 报告中脱敏的变量名 |
| `ports` | 是 | — | 至少一个端口定义，键为端口别名（如 `dut`） |
| `defaults` | 否 | 见 §2.2 | 步骤默认值 |
| `setup` | 否 | [] | 前置步骤，失败则终止（仍执行 teardown） |
| `steps` | 是 | — | 主步骤，至少一步 |
| `teardown` | 否 | [] | 无论成败都执行 |
| `report` | 否 | html+junit+json | 报告格式与标题 |
| `allow_destructive` | 否 | false | 允许执行 `destructive` 指令 |
| `timeout_ms` | 否 | 600000 | 套件总超时 |
| `on_failure` | 否 | `abort` | `abort` / `continue` |

### 2.2 `defaults`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `timeout_ms` | 1000 | `expect` 未声明时的超时 |
| `retries` | 0 | 步骤重试次数 |
| `retry_delay_ms` | 100 | 重试前等待 |
| `retry_on` | `timeout` | `timeout` / `assertion` / `any` |
| `inter_step_delay_ms` | 0 | 步骤之间的固定间隔（少用，优先用 `expect`） |
| `drain_before_send` | false（套件示例中建议 true） | 发送前清空接收缓冲 |
| `on_failure` | `abort` | 套件级失败策略 |

> `drain_before_send` 默认 false 以保持手动调试直觉；自动化套件建议在 `defaults` 中设为 true，避免上一条残留响应造成假通过。

### 2.3 端口定义

| 字段 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `match` | 二选一 | — | 设备匹配条件：`port` / `serial` / `vid`+`pid` / `description`（正则） |
| `port` | 二选一 | — | 固定端口名（如 `COM5`），优先级最高；不推荐跨机使用 |
| `baud` | 否 | 115200 | 波特率 |
| `data_bits` | 否 | 8 | 5–8 |
| `parity` | 否 | none | none/even/odd/mark/space |
| `stop_bits` | 否 | 1 | 1/1.5/2 |
| `flow` | 否 | none | none/rtscts/xonxoff/dsrDtr |
| `dtr` / `rts` | 否 | true | 打开时置位 |
| `encoding` | 否 | utf-8 | 文本解码 |
| `framing` | 否 | `{mode: line, delimiter: "\r\n", strip: true}` | 见协议规范 §3 |
| `timeout_ms` | 否 | 500 | 打开与单次读的默认超时（不覆盖 `expect.timeout_ms`） |
| `auto_reconnect` | 否 | false | 自动化中默认关闭 |

**匹配优先级**：`port`（含 CLI 覆盖）> `serial` > `vid+pid+serial` > `vid+pid+description` > `vid+pid`。命中多个设备时终止并提示 `PORT_AMBIGUOUS`，不自动选择。

**端口覆盖**：CLI `--port-map dut=COM7` 优先于套件中的任何匹配；GUI 运行时可在弹窗中逐端口选择。

---

## 3. 步骤

每个步骤是一个映射；`name` 可选（默认由动作生成）。一个步骤可以组合 `send` + `expect` + `assert`（按此顺序执行）；其余动作类型互斥。

### 3.1 组合规则

| 组合 | 是否允许 | 说明 |
| --- | --- | --- |
| `send` + `expect` + `assert` | ✅ | 最常用：发指令、等响应、断言 |
| `expect` + `assert` | ✅ | 被动等待（如监听广播） |
| `send` 单独 | ✅ | 只发不等 |
| `delay` / `set` / `for_each` / `call` / `open` / `close` / `reconnect` / `wait_port` / `note` / `skip_if` / `snapshot` | 互斥 | 不能与 `send`/`expect` 同时出现（`skip_if` 除外，可附加到任意步骤） |

### 3.2 `send`

| 字段 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `port` | 是 | — | 端口别名 |
| `text` / `hex` / `file` | 三选一 | — | 载荷；`text` 支持 `${var}` 与转义 |
| `line_ending` | 否 | 套件/端口默认 | none/lf/cr/crlf；仅 `text` |
| `encoding` | 否 | 继承端口 | 仅 `text` |
| `drain_before_send` | 否 | 继承 defaults | 发送前清空接收缓冲 |
| `checksum` | 否 | — | 仅 `hex`，见协议规范 §6 |
| `chunk_size` / `chunk_delay_ms` | 否 | 4096 / 0 | 仅 `file` |

```yaml
- send:
    port: dut
    hex: "01 03 00 00 00 02"
    checksum: { algorithm: crc16_modbus, placement: append, endian: little }
```

### 3.3 `expect`

| 字段 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `port` | 是 | — | 端口别名 |
| `timeout_ms` | 否 | defaults.timeout_ms | 业务超时 |
| `first_byte_ms` | 否 | — | 可选：要求首个响应字节在 N ms 内到达 |
| `capture` | 否 | — | 捕获组到变量（简写时可用） |
| `consume` | 否 | true | 命中后推进游标 |
| `matchers` | 二选一 | — | 匹配器数组（完整写法） |
| `contains` / `equals` / `regex` / `hex` / `json_path` / `crc` / `silence` / `byte_count` | 二选一 | — | 单匹配器简写 |

简写与完整写法等价：

```yaml
# 简写
expect: { port: dut, regex: "^OK$", capture: { ok: 1 }, timeout_ms: 500 }

# 完整
expect:
  port: dut
  timeout_ms: 500
  matchers:
    - { type: regex, pattern: "^OK$", capture: { ok: 1 } }
```

匹配细节见 [协议规范 §5](protocol-and-command-spec.md#5-匹配器参考)。

### 3.4 `assert`

- 数组，每项为字符串表达式；全部为真才通过。也接受单个字符串（等价于单元素数组）。
- 表达式在变量插值后求值；数值字符串在比较时自动转数字。
- 变量未定义 → 运行错误（不是失败），报 `SUITE_INVALID`；除非使用 `${var:-default}`。

```yaml
assert:
  - "${temp} >= -40 and ${temp} <= 125"
  - "len(${device_id}) == 6"
```

### 3.5 其他动作

| 动作 | 语法 | 说明 |
| --- | --- | --- |
| `delay` | `delay: 200` 或 `delay: {ms: 200}` | 毫秒；上限 600000 |
| `set` | `set: {key: value}` | 赋值/覆盖变量，值先做插值 |
| `for_each` | 见 §5 | 数据驱动循环 |
| `call` | `call: {suite: common/power_on.sbsuite.yaml, vars: {...}}` | 调用子套件；子套件失败则本步骤失败 |
| `command` | `command: {name: "温控板/读取温度", vars: {...}}` | 执行指令库中的指令（含其期望响应） |
| `open` | `open: {port: aux}` | 动态打开端口 |
| `close` | `close: {port: aux}` | 关闭端口 |
| `reconnect` | `reconnect: {port: aux, reset_dtr: true}` | 关闭再打开（可用于波特率切换后） |
| `wait_port` | `wait_port: {match: {vid: "1A86", pid: "7523"}, timeout_ms: 5000}` | 等待设备出现 |
| `note` | `note: "此处等待设备重启"` | 写入报告与时间线 |
| `skip_if` | `skip_if: "${env} != 'prod'"` | 条件跳过当前步骤 |
| `snapshot` | `snapshot: "关键状态"` | 在捕获中插入 MARK |

### 3.6 重试与失败

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `retries` | 0 | 首次之外的重试次数（0–5） |
| `retry_on` | timeout | timeout / assertion / any |
| `retry_delay_ms` | 100 | 重试等待 |
| `on_failure` | 继承套件 | `abort` / `continue`（步骤级覆盖） |

- 重试会重新执行整个步骤（send + expect + assert），不是只重发。
- 每次重试前默认 drain（可在步骤内关闭）。
- 断言失败只在 `retry_on` 包含 `assertion` 时重试。
- `teardown` 中的失败不覆盖主失败，但会将运行状态标记为 `error`。

---

## 4. 变量与插值

### 4.1 语法

| 写法 | 含义 |
| --- | --- |
| `${name}` | 变量值；未定义则报错 |
| `${name:-default}` | 未定义或为空时使用默认值 |
| `$${name}` | 字面量 `${name}`（不插值） |

- 插值发生在 `send.text`、`assert`、`set`、`note`、`skip_if`、`for_each` 的循环体与 `command.vars` 中。
- `send.hex` 中的 `${var}` 也支持，但值必须是合法 HEX 片段（如 `${payload}` 展开为 `01 02`）。
- 变量名：`[A-Za-z_][A-Za-z0-9_]*`；`row.` 前缀仅用于数据行。

### 4.2 优先级

`--var`（CLI）> `--secret-var`（CLI）> 套件 `variables` > 捕获变量 > 内建变量。

内建变量：`${run.id}`、`${run.started_at}`、`${run.suite_name}`、`${port.<key>.device}`（运行时解析）。

### 4.3 脱敏

- `secret_vars` 中的变量在 HTML/JSON/JUnit 的日志与消息中替换为 `***`。
- `--secret-var password=...` 会自动加入脱敏集合。
- 发送的原始字节仍可能包含明文指令；报告默认显示 HEX，文本视图对 secret 变量做替换。若设备要求明文密码，建议仅在本地运行并关闭录制。

### 4.4 表达式

**允许**：数字/字符串/布尔字面量、变量、`+ - * / % **`、比较、`and/or/not`、`in`、括号、白名单函数。

**函数**：`len`、`int`、`float`、`str`、`bool`、`abs`、`min`、`max`、`round`、`hex`、`crc16(data, algo)`、`crc8(data, algo)`、`sum8(data)`、`xor8(data)`、`startswith(a,b)`、`endswith(a,b)`、`contains(a,b)`。

**禁止**：属性访问、下标、导入、lambda、任意函数调用、文件/网络访问。

**示例**

```yaml
assert:
  - "float(${temp}) > 20"
  - "startswith(${version}, 'v2.')"
  - "crc16(${frame_hex}, 'crc16_modbus') == ${crc_expected}"
```

> 表达式求值器对单个表达式的执行时间设置 100ms 上限，超时判为配置错误。

---

## 5. 数据驱动

```yaml
steps:
  - name: 遍历波特率
    for_each:
      file: data/baud_cases.csv
      as: row
    do:
      - name: 设置波特率 ${row.baud}
        command: { name: "通用/设置波特率", vars: { baud: "${row.baud}" } }
      - assert: "${row.expected} == 'ok'"
```

| 字段 | 说明 |
| --- | --- |
| `file` | CSV（首行为表头）或 JSON（数组对象）；路径相对套件文件 |
| `as` | 行变量前缀，默认 `row`；通过 `${row.列名}` 访问 |
| `do` | 循环体（步骤数组），每行执行一次；嵌套上限 3 层 |
| `name` | 支持 `${row.x}` 插值，报告中体现数据行 |

- CSV 使用 UTF-8；空值转为空串；列名去首尾空格。
- JSON 必须是对象数组；嵌套对象用 `${row.a.b}` 访问（仅限数据行插值，不进入表达式沙箱）。
- 单套件数据行上限 5000；超出报 `SUITE_INVALID`。

---

## 6. 多端口与子套件

### 6.1 多端口

```yaml
ports:
  master: { match: { serial: "M-001" }, baud: 115200 }
  slave:  { match: { serial: "S-001" }, baud: 115200 }

steps:
  - name: 主发
    send: { port: master, text: "PING\r\n" }
  - name: 从收
    expect: { port: slave, contains: "PING", timeout_ms: 500 }
  - name: 从回
    send: { port: slave, text: "PONG\r\n" }
  - name: 主收
    expect: { port: master, contains: "PONG", timeout_ms: 500 }
```

- 每个端口独立读线程与缓冲；步骤按顺序执行，跨端口时序依赖真实设备响应。
- 报告按端口分栏展示时间线，便于看清「谁先谁后」。
- 默认串行执行；`parallel` 块为 Phase 2。

### 6.2 子套件

- `call` 会创建独立的运行上下文（变量隔离），父套件的 `--var` 与端口映射默认继承，可在 `vars` 中覆盖。
- 子套件失败时，父步骤失败；报告中嵌套展示子步骤。
- 递归深度上限 5，禁止循环调用（lint 检查）。

---

## 7. 报告

### 7.1 目录结构

```
runs/2026-12-10T10-21-03_温控板回归/
├─ report.html          # 单文件，无外部依赖
├─ junit.xml
├─ result.json
├─ run.log              # 运行日志（含脱敏）
├─ suite.resolved.yaml  # 解析后的套件（secret 已替换）
└─ artifacts/
   ├─ step-003-sent.hex
   ├─ step-003-received.sblog
   └─ step-003-context.txt
```

### 7.2 JUnit XML 映射

| JUnit 元素 | 来源 |
| --- | --- |
| `<testsuite name>` | 套件 `name` |
| `tests` | 主步骤 + setup + teardown 总数 |
| `failures` | `assert` 失败、匹配失败 |
| `errors` | 运行错误（端口异常、配置错误、内部错误） |
| `skipped` | `skip_if` 命中、`--allow-missing` |
| `<testcase classname>` | 套件文件名（不含扩展名） |
| `<testcase name>` | 步骤名（含序号与数据行标识） |
| `<failure message>` | 断言/匹配失败摘要 |
| `<system-out>` | 发送 HEX、接收 HEX（截断）、端口、耗时 |
| `time` | 秒，保留 3 位小数 |

示例：

```xml
<testsuite name="温控板回归" tests="3" failures="1" errors="0" skipped="0" time="2.431">
  <testcase classname="温控板回归" name="01 设置目标温度" time="0.052"/>
  <testcase classname="温控板回归" name="02 读取温度" time="0.031">
    <failure message="assertion failed: abs(float(26.2) - 25) &lt;= 0.5">...</failure>
    <system-out>TX: 47 45 54 5F 54 45 4D 50 0D 0A
RX: 54 45 4D 50 3D 32 36 2E 32 43 0D 0A</system-out>
  </testcase>
  <testcase classname="温控板回归" name="03 复位" time="0.210"/>
</testsuite>
```

### 7.3 JSON 结构

```json
{
  "run": {
    "id": "run_20261210_102103_ab12",
    "suite": "温控板回归",
    "status": "failed",
    "started_at": "2026-12-10T10:21:03.114Z",
    "finished_at": "2026-12-10T10:21:05.545Z",
    "duration_ms": 2431,
    "exit_code": 1
  },
  "ports": {
    "dut": { "device": "COM5", "vid": "1A86", "pid": "7523", "serial": "T-001", "baud": 115200 }
  },
  "steps": [
    {
      "index": 2,
      "name": "读取温度",
      "status": "failed",
      "duration_ms": 31,
      "sent": "47 45 54 5F 54 45 4D 50 0D 0A",
      "received": "54 45 4D 50 3D 32 36 2E 32 43 0D 0A",
      "assertions": [{ "expr": "abs(float(${temp}) - 25) <= 0.5", "result": false, "message": "1.2 > 0.5" }],
      "artifacts": ["artifacts/step-003-context.txt"]
    }
  ]
}
```

### 7.4 HTML

- 顶部：套件名、结果徽标、开始时间、总耗时、端口映射。
- 中部：步骤列表（状态、耗时、端口），点击展开收发 HEX/文本、断言、失败上下文。
- 底部：环境信息（OS、版本、串口参数）、日志下载。
- 单文件内联 CSS/JS，可离线打开、可归档。

---

## 8. CLI

### 8.1 全局选项

| 选项 | 说明 |
| --- | --- |
| `--config PATH` | 指定配置文件（默认 `~/.serialbench/config.toml`） |
| `-v/--verbose` | 详细日志（可重复） |
| `-q/--quiet` | 仅输出结果与错误 |
| `--json` | 机器可读输出（适用大部分命令） |
| `--no-color` | 关闭颜色（CI 默认开启） |
| `--transport serial\|loopback` | 传输实现；`loopback` 用于无硬件冒烟（写入回显到接收） |
| `--version` | 版本 |

### 8.2 `list`

```bash
serialbench list
serialbench list --json
serialbench list --all          # 含非串口设备（尽力）
serialbench list --watch        # 持续输出增删事件（JSONL）
```

输出字段：`device`、`description`、`manufacturer`、`vid`、`pid`、`serial`、`interface`、`is_open`。

### 8.3 `monitor`

```bash
serialbench monitor COM5 --baud 115200 --hex --timestamp --log cap.sblog
serialbench monitor /dev/ttyUSB0 --baud 921600 --duration 10
```

- 交互式：输入文本发送，`Ctrl+C` 退出；`/hex 01 02` 切到 HEX 发送；`/close` 断开。
- `--duration` 到期自动退出（CI 友好）。
- 只读模式：`--read-only` 不接收键盘输入。

### 8.4 `send`

```bash
serialbench send COM5 --text "AT" --expect OK --timeout 1000
serialbench send COM5 --hex "01 03 00 00 00 02" --crc crc16_modbus --expect-hex "01 03 04 ?? ?? ?? ?? ** **"
serialbench send COM5 --file payload.bin --chunk 4096 --chunk-delay 10
```

| 选项 | 说明 |
| --- | --- |
| `--text/--hex/--file` | 三选一 |
| `--line-ending` | none/lf/cr/crlf |
| `--expect` / `--expect-hex` / `--expect-regex` | 期望响应（最多一个） |
| `--timeout` | 默认 1000ms |
| `--retries` / `--retry-delay` | 重试 |
| `--drain` | 发送前清空 |
| `--crc` | 附加校验和算法 |
| `--json` | 输出发送/接收字节与结果 |

退出码：命中 0；超时 1；端口问题 3；参数错误 2。

### 8.5 `run`

```bash
serialbench run suite.sbsuite.yaml \
  --port-map dut=COM5 \
  --var target_temp=30 \
  --secret-var password="$DEVICE_PASSWORD" \
  --report runs/ \
  --junit runs/junit.xml \
  --json runs/result.json \
  --allow-missing \
  --timeout-scale 1.0
```

| 选项 | 说明 |
| --- | --- |
| `--port-map KEY=DEVICE` | 覆盖端口匹配，可多次 |
| `--var KEY=VALUE` | 覆盖变量，可多次 |
| `--secret-var KEY=VALUE` | 覆盖变量并加入脱敏 |
| `--report DIR` | 报告根目录；默认 `./runs/` |
| `--junit FILE` | 额外写出 JUnit（默认报告目录内已有） |
| `--json FILE` | 额外写出 JSON |
| `--fail-fast` | 覆盖套件设置，首个失败即停止 |
| `--allow-missing` | 端口缺失时跳过而非失败 |
| `--allow-destructive` | 允许 destructive 指令 |
| `--timeout-scale F` | 全局超时倍率（0.1–10），用于慢设备 |
| `--dry-run` | 解析、校验、打印端口映射与步骤计划，不做 IO |
| `--seed N` | 固定随机种子（若未来引入随机） |

退出码见 §8.9。

### 8.6 `lint`

```bash
serialbench lint suite.sbsuite.yaml
serialbench lint suites/ --strict --json
```

检查项：

- YAML 语法、未知字段（`--strict` 下报错，否则警告）。
- 变量未定义、循环调用、递归过深。
- 端口匹配缺失/冲突、`port` 与 `match` 同时缺失。
- 匹配器参数（HEX 长度、`**` 次数、正则编译、捕获组存在）。
- 表达式语法与白名单。
- `destructive` 指令未声明 `allow_destructive`。
- 文件载荷路径是否存在、是否越界。
- 数据文件表头与 `${row.x}` 引用一致性。

退出码：0 通过；2 存在错误。

### 8.7 `replay`

```bash
serialbench replay cap.sblog --port COM5 --speed 1.0
serialbench replay cap.sblog --port COM5 --speed 5 --loop 3
```

- 默认压缩 >5s 的空闲；`--no-compress` 关闭。
- `--loop N` 重复回放；`--read` 同时读取（默认只写）。
- 回放结束打印发送字节数、耗时、CRC 校验结果（捕获文件完整性）。

### 8.8 `doctor` / `export-commands`

```bash
serialbench doctor
serialbench doctor --json --export diag.zip
serialbench export-commands commands.yaml --group 温控板
```

- `doctor` 检查：端口枚举、驱动线索、权限、占用、回环、版本；`--export` 打包诊断（脱敏）。
- `export-commands` 导出指令库为 YAML（格式与套件 `command` 引用兼容），便于入 Git。

### 8.9 退出码

| 码 | 含义 | CI 处理 |
| --- | --- | --- |
| 0 | 全部通过 / 被跳过 | 成功 |
| 1 | 测试失败（断言、超时、匹配失败） | 失败，附报告 |
| 2 | 套件/参数/配置错误 | 失败，修用例 |
| 3 | 硬件不可用（缺失、占用、权限、歧义） | 失败或跳过（按 `--allow-missing`） |
| 4 | 内部错误 | 失败，附诊断包 |

---

## 9. CI 集成

### 9.1 带硬件的 self-hosted runner

```yaml
# .github/workflows/serial-regression.yml
name: serial-regression
on: [push, workflow_dispatch]

jobs:
  test:
    runs-on: [self-hosted, windows, serial]
    steps:
      - uses: actions/checkout@v4

      - name: Install
        run: pipx install ./serialbench

      - name: Ports
        run: serialbench list --json

      - name: Run suite
        run: >
          serialbench run tests/smoke.sbsuite.yaml
          --port-map dut=COM5
          --report runs/
          --junit runs/junit.xml
          --json runs/result.json

      - name: Upload reports
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: serial-reports
          path: runs/
```

- runner 上固定设备名（udev/符号链接或固定 USB 口），套件优先用序列号匹配。
- 同一设备同一时间只允许一个 job（runner 标签或锁文件）。
- `if: always()` 上传报告；JUnit 交给测试面板解析。

### 9.2 无硬件冒烟

- `serialbench run --transport loopback`：写入回显到接收，适合验证 YAML、变量、断言与报告链路。
- Linux/macOS 可用 PTY 对 + 仓库内 `tests/fixtures/fake_device.py` 模拟真实设备。
- 冒烟套件应只断言「协议正确性」，不依赖真实时序。

### 9.3 CI 约定

- 报告与捕获作为 artifact 保留 14–30 天。
- 失败时自动上传诊断包（`doctor --export`）。
- 不在 CI 中开启自动重连；失败要暴露而不是被掩盖。
- 需要 `destructive` 的套件单独打标签，默认流水线不执行。

---

## 10. 编写建议

1. **先 drain 再发**：自动化套件把 `drain_before_send` 设为 true，避免旧响应误匹配。
2. **用稳定标记断言**：优先匹配 `OK`/帧头/CRC，不要匹配整段日志。
3. **少用固定 delay**：用 `expect` 等待事件；确需等待时写明原因。
4. **每步都有超时**：默认 1s，慢设备显式调大；不要依赖套件总超时兜底。
5. **teardown 必须复位设备**：断电/复位/关闭端口，保证下一次运行干净。
6. **变量命名可读**：`expected_temp` 优于 `t`；secret 变量显式声明。
7. **套件入 Git**：与固件版本一起 review；报告不入库。
8. **失败可复现**：保留 `.sblog` 与 `suite.resolved.yaml`，附在 issue 中。

---

## 11. 校验错误示例

| 错误 | 提示 |
| --- | --- |
| `steps[3].expect.regex` 编译失败 | `regex error at steps[3]: unterminated character set` |
| `${target_temp}` 未定义 | `undefined variable 'target_temp' (steps[2].send); define in variables or --var` |
| `ports.dut` 同时有 `port` 与 `match` | `port and match are mutually exclusive (ports.dut)` |
| `hex` 模式 `**` 出现两次 | `wildcard '**' may appear at most once (steps[4].expect.matchers[0])` |
| 捕获组不存在 | `capture group 'value' not found in regex (steps[5].expect)` |
| `destructive` 未授权 | `command '擦除Flash' is destructive; set allow_destructive: true or pass --allow-destructive` |
| 数据文件列不存在 | `column 'temp' not found in data/baud_cases.csv (header: baud, expected)` |
| 子套件循环 | `recursive suite call: a.yaml -> b.yaml -> a.yaml` |
