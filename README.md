# qBittorrent M-Team Tracker Migrator

这是一个小型、稳健、可回滚的 qBittorrent M-Team tracker 账号迁移工具。它连接 qBittorrent WebUI API，扫描任务里的 tracker URL，按配置规则把旧账号 tracker URL 整体替换为新账号 tracker URL。

它只修改 tracker URL，不移动文件、不删除任务、不重新校验、不修改保存路径、不修改分类和标签。

## 适用场景

- qBittorrent 任务和文件都保留在原实例中，只想把 M-Team tracker 从旧账号切到新账号。
- 旧 tracker URL 形态较多，需要先扫描归类，再按规则映射到不同的新 tracker URL。
- 希望先 dry-run、再 limit=1/10 小批量测试，最后全量执行。
- 希望每次执行都有 CSV/JSON 报告和 rollback JSON。

## 不适用场景

- 需要重新导入 torrent、移动文件、修改保存目录或重建 qB 实例。
- 需要绕过 PT 站规则或自动判断站点是否允许账号迁移。
- 需要复杂 GUI、任务调度或长期后台服务。
- 非 qBittorrent WebUI API 环境。

## 风险提示

PT 站点关于账号、passkey、tracker URL、做种迁移的规则风险需要你自行确认。本工具只执行你在本机配置的 qBittorrent tracker URL 修改，不判断站点规则是否允许。

## 安装

要求 Python 3.10+。

Windows 一键启动 GUI：

```bat
start_gui_windows.bat
```

首次运行会自动创建 `.venv` 并安装依赖，之后会直接启动 GUI。

```bash
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

Linux/macOS：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## GUI

项目带一个简单中文 Tkinter GUI，不额外增加依赖。它可以编辑常用配置、选择运行模式、设置处理数量、选择回滚文件，并实时显示 `migrator.py` 的命令输出；实际迁移逻辑仍然走同一个 CLI。

启动：

```bash
python gui.py
```

GUI 中默认是 dry-run。勾选 `真实执行修改` 后才会传入 `--execute`，并且会再次弹窗确认。

GUI 的“配置”页可以编辑：

- qB WebUI 地址、用户名、密码、超时。
- tracker 关键词、分类过滤、标签过滤。
- 旧 key 自动识别，无需手填。
- 新 tracker URL，格式为 `key=url`，每行一个。
- replacement rules，使用表格添加、更新、删除。
- `allow_first_match`、默认 dry-run、默认 limit、reannounce、防重复 tracker、输出目录。

第一次使用时建议从 `config.example.yaml` 读取后，点击 `另存为` 保存成 `config.yaml`，再运行 scan。

推荐的 GUI 流程：

1. 在“配置 -> 基础”里填 qB WebUI。
2. 在“配置 -> 规则”里填新账号 tracker URL，格式为 `tracker_a=https://...`。
3. 到“运行”页点击“一键扫描并导入规则”。
4. GUI 会自动保存配置、执行 scan、读取最新扫描报告，并生成替换规则。
5. 检查导入的规则，把每条规则的目标新 tracker key 调整正确。
6. 保存配置，再 dry-run 迁移。

## 配置 qB WebUI

复制示例配置：

```bash
copy config.example.yaml config.yaml
```

Linux/macOS：

```bash
cp config.example.yaml config.yaml
```

编辑 `config.yaml`：

```yaml
qbittorrent:
  url: "http://192.168.1.100:8080"
  username: "admin"
  password: "password"
  timeout_seconds: 20
```

确认 NAS Docker 中的 qBittorrent WebUI 可以从运行脚本的机器访问。

## 自动识别旧账号身份字段

默认不需要手工填写旧 key。工具会在 scan 和 migrate 时从 M-Team tracker URL 中自动识别常见身份字段，例如 `passkey`、`authkey`、`token`、`key`。

```yaml
old_identity_values: []

identity_detection:
  enabled: true
  query_keys:
    - "passkey"
    - "pass_key"
    - "authkey"
    - "auth_key"
    - "token"
    - "key"
    - "announce_key"
  regex_patterns: []
```

迁移模式只处理同时满足这些条件的 tracker：

- URL 是 http 或 https。
- URL 包含 `filters.tracker_keywords` 中任意关键词，例如 `m-team`。
- URL 包含配置或自动识别出的身份字段。
- URL 命中 `replacement_rules` 中某条规则。

## 配置新 tracker URL

用新账号添加几个 M-Team 种子，从 qB 里查看这些新任务的 tracker URL，把完整 URL 填进 `new_tracker_urls`。

```yaml
new_tracker_urls:
  tracker_a: "https://tracker1.example.com/announce.php?passkey=NEW_PASSKEY"
  tracker_b: "https://tracker2.example.com/announce.php?passkey=NEW_PASSKEY"
```

注意：工具会整体替换 tracker URL，不会只替换 passkey，也不会保留旧域名、旧路径或旧协议。

## 先运行 Scan

```bash
python migrator.py scan --config config.yaml
```

scan 不会修改 qB。它会输出：

- 总 torrents 数。
- 总 trackers 数。
- M-Team tracker 数。
- 去重 tracker URL 列表。
- 每种 URL 出现次数和关联任务数。
- 是否包含旧账号身份字段。
- 每种 URL 最多 5 个任务名示例。
- 建议如何配置 `replacement_rules`。

报告会写到 `output/scan_report_*.csv` 和 `output/scan_report_*.json`。

## 编写 Replacement Rules

根据 scan 报告里的 `normalized_host`、`normalized_path`、`tracker_url`，把不同旧 tracker 分组映射到不同的新 tracker。

如果使用 GUI，直接在“配置 -> 规则”页操作：

1. 在“新 Tracker URL”里填 `key=url`，每行一个。
2. 在“替换规则”表格下方填写“包含文本”和“目标”。
3. 通常不需要填正则。例如旧 tracker 是 `https://tracker-old-1.example.com/...`，包含文本填 `tracker-old-1` 即可。
4. 点击“添加”或“更新选中”，最后点击顶部“保存”。

也可以先运行 scan，然后点击“从扫描报告导入”，让 GUI 按扫描报告里的 tracker host 自动生成规则。导入后仍建议逐条确认目标新 tracker key 是否正确。

如果只配置了一个新 tracker key，GUI 会把导入规则全部指向它。如果配置了多个新 tracker key，GUI 会优先按 tracker host 做简单匹配；匹配不到时使用当前选中的目标 key。

CLI 用户仍可直接编辑 YAML：

```yaml
replacement_rules:
  - name: "old tracker group 1 to tracker_a"
    match_contains:
      - "tracker-old-1"
    target_new_tracker_key: "tracker_a"

  - name: "old tracker group 2 to tracker_b"
    match_regex: "https?://tracker-old-2\\.example\\.com/.+"
    target_new_tracker_key: "tracker_b"
```

匹配规则：

- `match_regex` 优先于 `match_contains`。
- `match_contains` 中任意字符串出现在 URL 中即命中。
- 默认 `allow_first_match: false`，如果一个 tracker 同时命中多条规则，会标记为 `ambiguous` 并跳过。
- 如果确认只想使用第一条命中的规则，可以设置 `allow_first_match: true`。

## Dry-run

默认就是 dry-run。下面两条效果等价：

```bash
python migrator.py migrate --config config.yaml
python migrator.py migrate --config config.yaml --dry-run
```

dry-run 会生成迁移报告、备份 JSON 和 rollback JSON，但不会修改 qB。

## Limit 测试

默认 `limit: 1`，避免误操作。真实修改必须显式传入 `--execute`。

先只改 1 条：

```bash
python migrator.py migrate --config config.yaml --limit 1 --execute
```

确认 qB 和 M-Team 新账号后台做种正常后，再测试 10 条：

```bash
python migrator.py migrate --config config.yaml --limit 10 --execute
```

全量执行：

```bash
python migrator.py migrate --config config.yaml --limit all --execute
```

## 回滚

迁移会生成 `output/rollback_*.json`。先 dry-run 回滚：

```bash
python migrator.py rollback --config config.yaml --rollback-file output/rollback_xxx.json --dry-run
```

确认后真实回滚：

```bash
python migrator.py rollback --config config.yaml --rollback-file output/rollback_xxx.json --execute
```

rollback 会根据 infohash 找回任务，把新 tracker URL 改回旧 tracker URL。如果任务不存在、tracker 不存在或已经被手工改动，会记录错误并继续处理下一条。

## 重复 Tracker 处理

如果某个任务里已经有目标新 tracker：

- `prevent_duplicate_tracker: true` 时，工具不会把旧 tracker 再替换成相同的新 URL。
- 如果旧 tracker 和目标新 tracker 同时存在，工具会通过 qB API 移除旧 tracker，避免重复。
- 这种操作会记录在 rollback JSON 中，回滚时会把旧 tracker 加回来。

## Reannounce

配置：

```yaml
safety:
  reannounce_after_change: true
```

修改后工具会尝试调用 qB 的 reannounce。如果 qB API 不支持或调用失败，会写入 warning，不中断整体执行。

## 建议执行流程

1. 新账号添加几个 M-Team 种子，提取新账号的 tracker URL，填入 `new_tracker_urls`。
2. 运行 scan：
   ```bash
   python migrator.py scan --config config.yaml
   ```
3. 查看扫描报告，确认旧 M-Team tracker 有几类。
4. 根据旧 tracker 分类配置 `replacement_rules`。
5. dry-run：
   ```bash
   python migrator.py migrate --config config.yaml --dry-run
   ```
6. limit=1 测试：
   ```bash
   python migrator.py migrate --config config.yaml --limit 1 --execute
   ```
7. 去 qB 和 M-Team 新账号后台确认做种正常。
8. limit=10 测试：
   ```bash
   python migrator.py migrate --config config.yaml --limit 10 --execute
   ```
9. 全量执行：
   ```bash
   python migrator.py migrate --config config.yaml --limit all --execute
   ```
10. 如有问题，用 rollback JSON 回滚。

## 工具明确不会做的事

- 不删除任何 torrent 任务。
- 不删除任何文件。
- 不移动任何文件。
- 不修改 `save_path`。
- 不修改 `content_path`。
- 不修改分类 `category`。
- 不修改标签 `tags`。
- 不强制重新校验。

## 输出文件

scan：

- `scan_report_*.csv`
- `scan_report_*.json`

migrate：

- `migrate_report_*.csv`
- `migrate_backup_*.json`
- `rollback_*.json`
- `migrate_preflight_backup_*.json`
- `rollback_preflight_*.json`

rollback：

- `rollback_report_*.csv`
- `rollback_report_*.json`
