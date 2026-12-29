# 技术架构与数据模型

> 配套文档：[软件设计计划书](../软件设计计划书.md) · [串口协议与指令规范](protocol-and-command-spec.md) · [自动化套件与 CLI 规范](automation-and-cli-spec.md)
>
> 目标：GUI 与 CLI 共用一套核心引擎；核心层不依赖 Qt，可在无头环境与测试中独立运行。

---

## 1. 模块划分

```mermaid
flowchart TB
    subgraph 表现层
        UI[PySide6 GUI]
        CLI[Typer CLI]
    end

    subgraph 应用层
        SVC[SessionService]
        CMD[CommandService]
        RUN[SuiteRunner]
        REP[ReportService]
        DIAG[Diagnostics]
    end

    subgraph 领域核心
        PORT[PortEnumerator]
        SESS[PortSession]
        FRAME[FramingStrategy]
        MATCH[Matcher]
        CRC[Checksum]
        EXPR[ExpressionSandbox]
        CAP[CaptureRecorder]
        MODEL[Suite / Step 模型]
    end

    subgraph 基础设施
        SER[pyserial Transport]
        LOOP[Loopback / PTY Transport]
        DB[(SQLite)]
        FS[日志 / 捕获 / 报告文件]
        CFG[config.toml]
        BUS[EventBus]
    end

    UI --> SVC
    UI --> CMD
    UI --> RUN
    UI --> REP
    UI --> DIAG
    CLI --> SVC
    CLI --> CMD
    CLI --> RUN
    CLI --> REP
    CLI --> DIAG

    SVC --> SESS
    CMD --> SESS
    RUN --> SESS
    RUN --> MODEL
    RUN --> EXPR
    SESS --> FRAME
    SESS --> MATCH
    SESS --> CRC
    SESS --> CAP
    SVC --> PORT
    PORT --> SER
    SESS --> SER
    SESS --> LOOP
    SVC --> DB
    CMD --> DB
    RUN --> DB
    REP --> FS
    CAP --> FS
    PORT --> BUS
    SESS --> BUS
    RUN --> BUS
```

**依赖规则**

- 领域核心只依赖标准库与 pyserial 的类型定义；不 import PySide6、Typer、Rich。
- 应用层负责编排与事务；基础设施通过构造函数注入，便于测试替换。
- 事件总线解耦生产/消费：读线程只发事件，UI/CLI/记录器各自订阅，禁止在读线程做渲染或磁盘重活。

---

> **当前实现范围**：已实现 `core/`（端口、传输、会话、分帧、匹配器、校验和、捕获、指令、海尔 9603 Key 生成）、`infra/`（配置、SQLite、路径、脱敏）、`ui/` 与 `cli/`。下文的 `automation/`、套件报告、Alembic 迁移、`plugins/`、路径沙箱等为 Phase 2 规划，尚未实现；当前 SQLite 仅使用 `device_profile`、`connection_profile`、`command`、`setting` 四张表。

## 2. 目录结构

```
serialbench/
├─ pyproject.toml
├─ run_gui.py / serialbench.cmd / 启动 SerialBench.bat
├─ src/serialbench/
│  ├─ __init__.py            # __version__
│  ├─ __main__.py
│  ├─ core/
│  │  ├─ buffer.py           # ByteRing 环形缓冲
│  │  ├─ capture.py          # .sblog 读写
│  │  ├─ checksum.py         # sum8 / xor8 / crc8 / crc16_modbus / crc16_ccitt_false / crc32
│  │  ├─ command.py          # CommandSpec、RateLimiter、execute_command
│  │  ├─ errors.py           # 错误码、异常与统一错误分类
│  │  ├─ events.py           # EventBus
│  │  ├─ framing.py          # Line / Raw / IdleGap 分帧
│  │  ├─ haier9603.py        # 9603 帧/模板/Key 文件指令生成
│  │  ├─ matcher.py          # 文本/HEX/JSON/CRC/静默/字节数匹配器与 expect 解析
│  │  ├─ payload.py          # HEX/转义/行尾/载荷构建
│  │  ├─ ports.py            # PortEnumerator 与错误翻译
│  │  ├─ session.py          # PortSession 状态机、读/写线程、事件缓冲
│  │  └─ transport.py        # SerialTransport / LoopbackTransport
│  ├─ infra/
│  │  ├─ config.py           # TOML 配置（原子写入）
│  │  ├─ db.py               # SQLite（device_profile / connection_profile / command / setting）
│  │  ├─ paths.py            # 数据目录
│  │  └─ redact.py           # 诊断导出脱敏
│  ├─ ui/
│  │  ├─ app.py / context.py / main_window.py
│  │  ├─ workbench.py / terminal.py / log_model.py
│  │  ├─ command_drawer.py / key_generator.py / auto_test.py
│  │  ├─ diagnostics.py / settings.py / search.py
│  │  ├─ theme.py / widgets.py / icons.py
│  ├─ cli/
│  │  └─ main.py             # list / monitor / send / doctor / export-commands / gui
├─ tests/
├─ docs/
└─ imports/                  # 示例/导入用 YAML
```

---

## 3. 核心接口

### 3.1 Transport

```python
class Transport(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    def read(self, size: int) -> bytes: ...          # 阻塞至多 read_timeout
    def write(self, data: bytes) -> int: ...
    def flush_input(self) -> None: ...
    def flush_output(self) -> None: ...
    def set_dtr(self, value: bool) -> None: ...
    def set_rts(self, value: bool) -> None: ...
    def send_break(self, duration_ms: int = 250) -> None: ...
    @property
    def is_open(self) -> bool: ...
    @property
    def name(self) -> str: ...
```

实现：

| 实现 | 用途 |
| --- | --- |
| `SerialTransport` | 真实端口（pyserial），`exclusive=True`（平台支持时） |
| `LoopbackTransport` | 进程内回环，CI/无硬件测试；可注入错误与延迟 |
| `PtyTransport` | Linux/macOS 伪终端，测试分帧与套件 |
| `TcpTransport`（Phase 2） | 远程串口桥接 |

### 3.2 PortEnumerator

```python
@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str
    manufacturer: str
    vid: str | None
    pid: str | None
    serial_number: str | None
    interface: str | None
    hwid: str | None
    is_open: bool = False
    last_seen: float | None = None

class PortEnumerator:
    def snapshot(self) -> list[PortInfo]: ...
    def watch(self, on_added, on_removed, interval_ms: int = 500) -> None: ...
    def stop(self) -> None: ...
```

差分键：`(device, vid, pid, serial_number)`。事件去抖 300ms；`snapshot()` 使用 `list_ports.comports()`，过滤 `None`/重复项。

### 3.3 FramingStrategy

```python
class FramingStrategy(Protocol):
    def feed(self, chunk: bytes) -> list[bytes]:
        """把新到达的字节并入内部缓冲，返回新切分出的完整帧。"""
    def flush(self) -> list[bytes]:
        """超时/关闭时强制输出剩余数据。"""
```

| 实现 | 规则 | 适用 |
| --- | --- | --- |
| `LineFramer` | 按分隔符（默认 `\r\n`）切分，可保留/剥离分隔符，帧上限 64KB | AT、日志、文本协议 |
| `RawFramer` | 不分帧，每个读取块作为数据；由匹配器跨块扫描 | 二进制协议、未知帧 |
| `IdleGapFramer` | 自上次字节起空闲 ≥ gap（默认 20ms）即视为一帧，上限 64KB | 无分隔符但帧间有停顿的设备 |
| `LengthFieldFramer`（Phase 2） | 头部长度字段 + 负载 | 固定头二进制协议 |

### 3.4 Matcher

```python
@dataclass
class MatchResult:
    matched: bool
    start: int
    end: int
    decoded: str | None
    captures: dict[str, str]
    detail: str            # 失败原因/命中片段，供报告

class Matcher(Protocol):
    def match(self, buf: memoryview, cursor: int, encoding: str) -> MatchResult: ...
```

- 在 `PortSession` 的接收环形缓冲上扫描；`expect` 等待期间每次收到数据就重试匹配（增量扫描可缓存，数据量 <8MB 时直接重扫可接受）。
- 匹配成功返回 `end`，`consume=true` 时把游标推进到 `end`；`false` 则推进到 `start`（允许重叠匹配）。
- 超时由引擎控制，Matcher 本身不睡眠。

### 3.5 SuiteRunner

```python
class SuiteRunner:
    def __init__(self, suite: Suite, sessions: dict[str, PortSession],
                 vars: dict[str, str], reporter: Reporter, cancel: Event): ...
    def run(self) -> RunResult: ...
```

职责：解析端口映射 → 执行 setup → 逐步执行 → 失败策略 → 始终执行 teardown → 生成报告与退出码。步骤执行是同步的（在独立工作线程中），每个阻塞操作都带超时与取消检查。

### 3.6 EventBus

| 事件 | 负载 | 订阅方 |
| --- | --- | --- |
| `PortsChanged` | added/removed `PortInfo` | UI 端口面板、自动连接 |
| `SessionStateChanged` | port、from/to、错误码 | UI 状态栏、日志 |
| `DataReceived` | port、bytes、ts | 终端、录制、统计 |
| `DataSent` | port、bytes、ts | 终端、录制、统计 |
| `StatsUpdated` | rx/tx 字节、速率、溢出计数 | 状态栏 |
| `RunProgress` | run_id、step_index、status | 运行页、CLI |
| `StepFinished` | StepResult | 报告器、运行页 |
| `LogEvent` | level、message、context | 日志文件、诊断包 |

UI 侧用 Qt 的 queued connection 把事件转到主线程；CLI 侧直接同步消费。

---

## 4. 状态机与关键时序

### 4.1 PortSession 状态

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Opening: open()
    Opening --> Open: 成功
    Opening --> Closed: 失败
    Open --> Disconnecting: close()
    Open --> Disconnected: 读/写异常、设备移除
    Disconnected --> Opening: 自动重连（可选）
    Disconnecting --> Closed
```

- 状态变更由单一锁保护；`open/close` 幂等。
- 读线程只在 `Open` 状态运行；写线程消费队列，队列关闭即退出。
- `Disconnected` 保留最近的接收缓冲与统计，供诊断；重新打开时按配置决定是否清空。

### 4.2 发送并等待响应

```mermaid
sequenceDiagram
    participant U as UI/CLI
    participant S as PortSession
    participant W as Writer
    participant T as Transport
    participant R as Reader
    participant M as Matcher

    U->>S: send_and_expect(payload, matcher, timeout)
    S->>S: 可选 drain_input()
    S->>W: enqueue(bytes)
    W->>T: write(bytes)
    T-->>W: n
    W-->>S: DataSent
    loop 每次收到数据或 20ms 心跳
        R->>T: read(4096)
        T-->>R: chunk
        R->>S: 写入环形缓冲 + DataReceived
        S->>M: match(buffer, cursor)
        alt 命中
            M-->>S: MatchResult
            S-->>U: 成功（含 captures）
        else 超时
            S-->>U: TimeoutError（附最后 4KB）
        end
    end
```

### 4.3 热插拔

```mermaid
sequenceDiagram
    participant P as Poller
    participant E as EventBus
    participant A as AutoConnect
    participant U as UI

    P->>P: list_ports() 每 500ms
    P->>P: 与上次快照差分
    P->>E: PortsChanged(added/removed)
    E->>U: 更新列表与计数
    E->>A: 尝试匹配设备档案
    A->>A: 唯一匹配且允许 → 打开
    A-->>U: 状态提示
```

---

## 5. 录制格式 `.sblog`

**目标**：高吞吐、可流式写、可截断检测、可精确回放。二进制小端。

### 5.1 文件头

| 偏移 | 长度 | 字段 |
| --- | --- | --- |
| 0 | 4 | Magic `SBLG` |
| 4 | 2 | 版本 `0x0001` |
| 6 | 4 | 头部 JSON 长度 `N` |
| 10 | N | 头部 JSON（UTF-8） |
| 10+N | — | 记录区起始 |

头部 JSON：

```json
{
  "created_at": "2026-12-10T10:21:03.114Z",
  "app": "SerialBench 1.0.0",
  "os": "Windows 11 26100",
  "port": { "device": "COM5", "vid": "1A86", "pid": "7523", "serial": "T-001" },
  "params": { "baud": 115200, "data_bits": 8, "parity": "none", "stop_bits": 1, "flow": "none" },
  "encoding": "utf-8",
  "notes": "温控板复现"
}
```

### 5.2 记录

| 偏移 | 长度 | 字段 | 说明 |
| --- | --- | --- | --- |
| 0 | 1 | direction | `0x01` RX，`0x02` TX，`0x03` MARK，`0xFF` END |
| 1 | 1 | flags | bit0 丢弃标记，bit1 Break，其余保留 |
| 2 | 2 | reserved | 置 0 |
| 4 | 8 | ts_us | 相对录制开始的微秒数（u64） |
| 12 | 4 | length | 负载长度（u32） |
| 16 | length | payload | 原始字节 |
| 16+length | 4 | crc32 | 覆盖 direction..payload |

- `direction=0xFF` 且 `length=0` 表示正常结束；文件尾缺少结束记录、记录不完整或 CRC 不符都视为截断，读取时告警并保留已解析部分。
- 当前录制器按写入块记录原始字节，未强制拆分超过 64KB 的单条记录；写入按 1s 节流 flush，关闭文件时强制 flush。
- `MARK` 记录用于用户插入书签/注释，payload 为 UTF-8 文本。

### 5.3 回放

> **状态：Phase 2 规划，当前 .sblog 仅支持写入与读取，尚无回放命令。**

- 按 `ts_us` 差值 / `speed` 发送；空闲间隔 >5s 时默认压缩为 1s（`--no-compress` 可关闭）。
- 回放只写不读，避免与设备响应互相干扰；结束时打印发送字节数与持续时间。
- 回放不修改原文件；可指定 `--port` 与参数覆盖。

---

## 6. SQLite 数据模型

连接：`sqlite3`（标准库）+ WAL；当前使用 `Database._migrate_schema()` 增量补列（未使用 Alembic）。时间统一存 UTC ISO8601 文本。

> **实际 schema**：当前仅创建 `device_profile`、`connection_profile`、`command`、`setting` 四张表；下文的 `suite`、`test_run`、`step_result`、`capture` 为 Phase 2 规划，尚未创建。

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE device_profile (
  id                  TEXT PRIMARY KEY,
  name                TEXT NOT NULL UNIQUE,
  vid                 TEXT,
  pid                 TEXT,
  serial_number       TEXT,
  description_pattern TEXT,
  default_baud        INTEGER NOT NULL DEFAULT 115200,
  default_data_bits   INTEGER NOT NULL DEFAULT 8,
  default_parity      TEXT NOT NULL DEFAULT 'none',
  default_stop_bits   REAL NOT NULL DEFAULT 1,
  default_flow        TEXT NOT NULL DEFAULT 'none',
  auto_connect        INTEGER NOT NULL DEFAULT 0,
  notes               TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);
CREATE INDEX ix_device_vid_pid ON device_profile(vid, pid);

CREATE TABLE connection_profile (
  id                 TEXT PRIMARY KEY,
  name               TEXT NOT NULL UNIQUE,
  device_profile_id  TEXT REFERENCES device_profile(id) ON DELETE SET NULL,
  port_override      TEXT,
  baud               INTEGER NOT NULL DEFAULT 115200,
  data_bits          INTEGER NOT NULL DEFAULT 8,
  parity             TEXT NOT NULL DEFAULT 'none',
  stop_bits          REAL NOT NULL DEFAULT 1,
  flow               TEXT NOT NULL DEFAULT 'none',
  dtr                INTEGER NOT NULL DEFAULT 1,
  rts                INTEGER NOT NULL DEFAULT 1,
  read_timeout_ms    INTEGER NOT NULL DEFAULT 50,
  write_timeout_ms   INTEGER NOT NULL DEFAULT 2000,
  encoding           TEXT NOT NULL DEFAULT 'utf-8',
  auto_reconnect     INTEGER NOT NULL DEFAULT 0,
  reconnect_max      INTEGER NOT NULL DEFAULT 5,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE TABLE command (
  id                 TEXT PRIMARY KEY,
  group_name         TEXT NOT NULL DEFAULT '默认',
  name               TEXT NOT NULL,
  payload_type       TEXT NOT NULL,              -- text | hex | file
  payload            TEXT NOT NULL,
  encoding           TEXT NOT NULL DEFAULT 'utf-8',
  line_ending        TEXT NOT NULL DEFAULT 'cr',
  expect_json        TEXT,                       -- 匹配器数组
  timeout_ms         INTEGER NOT NULL DEFAULT 1000,
  retries            INTEGER NOT NULL DEFAULT 0,
  drain_before_send  INTEGER NOT NULL DEFAULT 0,
  risk_level         TEXT NOT NULL DEFAULT 'write',
  tags               TEXT NOT NULL DEFAULT '',
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL,
  UNIQUE(group_name, name)
);

CREATE TABLE suite (
  id           TEXT PRIMARY KEY,
  name         TEXT NOT NULL,
  path         TEXT NOT NULL UNIQUE,
  description  TEXT,
  last_run_id  TEXT,
  updated_at   TEXT NOT NULL
);

CREATE TABLE test_run (
  id            TEXT PRIMARY KEY,
  suite_id      TEXT REFERENCES suite(id) ON DELETE SET NULL,
  suite_name    TEXT NOT NULL,
  status        TEXT NOT NULL,                  -- passed | failed | error | aborted | skipped
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  duration_ms   INTEGER,
  env_json      TEXT NOT NULL DEFAULT '{}',
  report_dir    TEXT,
  exit_code     INTEGER,
  message       TEXT
);
CREATE INDEX ix_run_started ON test_run(started_at DESC);

CREATE TABLE step_result (
  id            TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL REFERENCES test_run(id) ON DELETE CASCADE,
  step_index    INTEGER NOT NULL,
  step_name     TEXT NOT NULL,
  port_key      TEXT,
  status        TEXT NOT NULL,                  -- passed | failed | skipped | error
  started_at    TEXT NOT NULL,
  duration_ms   INTEGER NOT NULL,
  sent_hex      TEXT,
  received_hex  TEXT,
  message       TEXT,
  artifact_path TEXT,
  UNIQUE(run_id, step_index)
);
CREATE INDEX ix_step_run ON step_result(run_id, step_index);

CREATE TABLE capture (
  id          TEXT PRIMARY KEY,
  port_name   TEXT NOT NULL,
  path        TEXT NOT NULL,
  format      TEXT NOT NULL DEFAULT 'sblog',
  size_bytes  INTEGER NOT NULL DEFAULT 0,
  started_at  TEXT NOT NULL,
  ended_at    TEXT,
  run_id      TEXT REFERENCES test_run(id) ON DELETE SET NULL,
  note        TEXT
);

CREATE TABLE setting (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
```

**保留策略**（启动时与每日执行）：

- `test_run` / `step_result`：保留 90 天；超出按 `started_at` 删除（级联步骤）。
- 报告目录：保留最近 200 次运行或 90 天，取先到者。
- 捕获：总大小上限默认 2GB，按时间从旧到新删除；被标记收藏的不删。
- SQLite 每 30 天 `VACUUM` 一次（低峰期）。

---

## 7. 并发与背压

| 组件 | 线程/模型 | 关键约束 |
| --- | --- | --- |
| 端口轮询 | 独立线程，500ms | 只做枚举与差分，不做 IO 打开 |
| 端口读 | 每端口 1 线程，阻塞 `read(4096)` | 不渲染、不写盘；只入缓冲并发事件 |
| 端口写 | 每端口 1 线程 + 队列 | 写队列上限 4MB/10k 条；满时抛 `BUFFER_OVERFLOW` |
| 自动化 | 每套件 1 工作线程 | 同步步骤；每步检查取消标志 |
| 报告/日志 | 后台线程/队列 | 不阻塞步骤；失败降级为警告 |
| UI | Qt 主线程 | 50ms 批量刷新；渲染只读快照 |

**环形缓冲**：每端口默认 8MB；写满时覆盖最旧数据并累加 `dropped_bytes`，通过 `StatsUpdated` 告警；UI 与录制器消费的是同一数据源，但录制器优先（在入缓冲前先写捕获缓冲，避免 UI 卡顿导致丢录制）。

**锁顺序**（避免死锁）：`Session.state_lock` → `Session.buffer_lock` → `Writer.queue_mutex`；禁止反向获取。

**取消**：`threading.Event` 贯穿引擎与步骤；`send_and_expect` 在等待循环中每 20ms 检查取消与截止时间。

---

## 8. 错误码

| 代码 | 触发 | 用户提示/处理 |
| --- | --- | --- |
| `PORT_NOT_FOUND` | 端口不存在 | 刷新列表；检查设备是否插入 |
| `PORT_BUSY` | 被其他进程占用 | 关闭占用程序（Windows 可用设备管理器/Process Explorer） |
| `PERMISSION_DENIED` | 无权限 | Linux 加入 `dialout`；macOS 检查驱动/隐私权限 |
| `DRIVER_MISSING` | 有 USB 设备但无串口节点 | 安装 CH340/CP210x/FTDI 驱动 |
| `DEVICE_DISCONNECTED` | 读/写时设备消失 | 检查线缆；可选自动重连 |
| `PARAM_INVALID` | 波特率/数据位等非法 | 按参数矩阵修正 |
| `WRITE_TIMEOUT` | 写阻塞超时 | 检查流控与设备状态 |
| `FRAME_OVERFLOW` | 单帧超过 64KB | 调整分隔符或改用 IdleGap |
| `BUFFER_OVERFLOW` | 环形缓冲/写队列溢出 | 降低速率/增大缓冲；报告会标注丢字节 |
| `RATE_LIMITED` | 超过每秒指令数上限 | 调整 `max_commands_per_second` 或降低发送频率 |
| `UNSUPPORTED_OPERATION` | 平台/驱动不支持（如 Break、1.5 停止位） | 更换适配器或调整参数 |
| `MATCH_TIMEOUT` | 期望响应超时 | 查看失败前后字节；确认波特率/行尾 |
| `ASSERTION_FAILED` | 断言不成立 | 查看捕获变量与原始响应 |
| `PORT_AMBIGUOUS` | 多个设备匹配同一档案 | 手动选择端口或补充序列号 |
| `SUITE_INVALID` | YAML/变量/端口映射错误 | 运行 `serialbench lint` 查看行号 |
| `INTERNAL_ERROR` | 未预期异常 | 导出诊断包并附日志 |

异常层次：`SerialBenchError(code, message, hint, context)`；UI 与 CLI 只消费 `code/message/hint`，日志记录完整 `context`（脱敏后）。

---

## 9. 配置

`~/.serialbench/config.toml`

```toml
[general]
language = "zh-CN"
theme = "system"
log_dir = "~/.serialbench/logs"
poll_interval_ms = 500
debounce_ms = 300

[terminal]
default_encoding = "utf-8"
default_line_ending = "cr"
timestamp_format = "%H:%M:%S.%f"
max_display_lines = 20000
ui_flush_ms = 50

[buffer]
ring_bytes = 8388608
write_queue_bytes = 4194304

[logging]
level = "info"
rotate_mb = 100
keep_files = 10
redact_patterns = ["(?i)(password|pwd|token)\\s*=\\s*(?:\"[^\"]*\"|'[^']*'|\\S+)"]
```

> 上述 `[capture]` 与 `[automation]` 段为规划中的配置项；当前 `Config.DEFAULTS` 实际包含 `general`、`terminal`、`buffer`、`capture`（部分字段）、`logging`、`window`、`paths`，尚未实现 `[automation]`。诊断包导出已使用 `logging.redact_patterns` 对配置与日志文本脱敏。

优先级：CLI 参数 > 环境变量（`SERIALBENCH_*`）> 套件内声明 > 用户配置 > 内置默认。

---

## 10. 打包与分发

| 平台 | 产物 | 备注 |
| --- | --- | --- |
| Windows | `SerialBench-<ver>-Setup.exe`（one-dir） | Inno Setup；不静默装驱动，提供驱动页链接 |
| macOS | `SerialBench.app`（zip/dmg） | 需要时公证；`cu.*` 端口优先展示 |
| Linux | AppImage / tar.gz | 附 udev 规则示例与 `dialout` 说明 |
| 通用 | `pipx install serialbench` | CLI + GUI 依赖；适合开发者 |

构建：PyInstaller spec 显式收集 Qt 插件与 pyserial 元数据；CI 三平台矩阵构建；产物带 SHA256。体积预期 80–150MB（Qt 占大头）。

---

## 11. 安全设计

- **表达式沙箱**（Phase 2）：只允许常量、变量、算术/比较/布尔、白名单函数（`len/int/float/str/abs/min/max/round/hex/crc16/crc8`）；禁止属性访问、下标越界、导入、调用任意对象。
- **路径约束**（Phase 2）：套件中的 `file` 载荷与报告路径限制在工作目录/显式允许目录内，拒绝 `..` 与绝对路径越界；当前指令库/CLI 的 `file` 载荷尚未做路径沙箱限制。
- **脱敏**：诊断包导出（UI/CLI）应用 `logging.redact_patterns` 对配置与日志文本脱敏；会话原始日志落盘保持原文以便排查。套件 `secret: true` 变量脱敏属 Phase 2。
- **无网络**：MVP 不发任何网络请求；更新检查关闭。
- **危险动作**：`destructive` 指令在 GUI 二次确认；CLI 必须 `--allow-destructive` 或套件 `allow_destructive: true`；仍受每秒指令数限制。
- **供应链**：锁定依赖版本（`uv.lock`），发布前 `pip-audit`；PyInstaller 产物签名（Windows/macOS）。
