# 网关日/周报（静态站）

同一 Windows 账号可在多台电脑跑。本目录可直接放进 Git 同步；**凭证、本机路径、历史 days/weeks 数据不要提交**。

## 目录说明

| 文件/目录 | 用途 |
|---|---|
| `build_gateway_daily_report.py` | 日/周报生成脚本 |
| `report.js` / `styles.css` | 静态页交互与样式 |
| `config.example.json` | 本机路径模板 → 复制为 `config.local.json` |
| `setup_task.ps1` | 注册「网关日报-静态站」每天 07:30（错过开机补跑） |
| `deps/query-superset/` | Superset 只读查询客户端（无密码；密码本机 DPAPI 另存） |
| `days/` / `weeks/` | 运行后生成（默认 gitignore） |
| `index.html` | 运行后生成的首页（日报+周报入口） |

## 另一台电脑：一次性准备

### 1. 环境

- Windows + **Python 3.10+**（本机现用 3.14 亦可）
- 能访问公司网 / Superset：`https://superset.akulaku.com`
- 把本仓库克隆或拷到本机，例如：`C:\Users\<你>\Desktop\网关日报`

### 2. 配置路径

```powershell
cd <本仓库目录>
copy config.example.json config.local.json
notepad config.local.json
```

按本机改三处（路径用正斜杠或双反斜杠均可）：

- `root`：报告落盘目录（建议就等于本仓库目录）
- `settle_dir`：对账结果汇总目录（没有可先照填；缺文件时第 5 页为空）
- `superset_query`：可填 `deps/query-superset/scripts/superset_query.py`，或本机 Cursor skill 路径

也可不写 `config.local.json`，改用环境变量：

- `GATEWAY_REPORT_ROOT`
- `GATEWAY_SETTLE_DIR`
- `GATEWAY_SUPERSET_QUERY`

### 3. 配置 Superset 登录（每台电脑各做一次）

密码用 **本机 Windows DPAPI** 加密保存，**不能**从另一台机器拷贝密文/密钥文件代替。

在本仓库目录执行：

```powershell
python deps\query-superset\scripts\superset_query.py configure
python deps\query-superset\scripts\superset_query.py auth
python deps\query-superset\scripts\superset_query.py doctor
```

`configure` 非密默认见 `deps/query-superset/references/company-setup.md`（URL / database id 等）。`auth` 交互输入你的账号密码。`doctor` 需 `SELECT 1` 成功。

若你平时用 Cursor skill，也可把 `deps/query-superset` 拷到：

`%USERPROFILE%\.cursor\skills\query-superset\`

脚本会自动优先找到。

### 4. 试跑

```powershell
# 日报（默认昨天）
python build_gateway_daily_report.py

# 指定日
python build_gateway_daily_report.py --date 2026-12-13

# 周报（周一～周日）
python build_gateway_daily_report.py --week 2026-12-07:2026-12-13
python build_gateway_daily_report.py --week-end 2026-12-13
```

打开 `index.html` 查看。JISDOR 官网超时可用：`--jisdor 18392`（当月 1 日值）。

### 5. 注册定时任务（可选，仅日报）

以**管理员或当前用户** PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_task.ps1
```

- 任务名：`网关日报-静态站`
- 每天 **07:30**，`StartWhenAvailable=True`（7:30 未开机 → 开机后补跑）
- 默认跑「昨天全日」日报；周报需手工或另加任务：

```powershell
# 例：每周一 08:15 跑上周完整周
schtasks 示例见 setup_task.ps1 注释
```

## 口径摘要（冻结）

- 国家：ID + PH
- 成功率：成功 / 全部创建（`status=100`）
- 金额：成功金额 → USD；IDR 用**当月 1 日 JISDOR**；PHP 默认脚本 `--php-fx`
- 六页：网关 / 支付网关+方式 / 网关账号 / 打款错误码 / 账号结算金额 / 业务维度
- 日报对比：环比=昨日；同比=上月同星期几（−28 天）
- 周报对比：环比=上周（−7 天）；同比=上月同星期周（−28 天）
- 周报第 5 页结算暂不汇总

## 同步注意

| 要同步（Git） | 不要同步 |
|---|---|
| 脚本、`report.js`、`styles.css`、`deps/`、说明、`config.example.json`、`setup_task.ps1` | `config.local.json`、密码/Cookie、`days/`/`weeks/` 业务结果（除非你明确要备份） |

两台电脑各自 `auth` 一次；改脚本在 Git 拉一下即可，无需拷凭证。

## 口述口令（给 Cursor Agent）

- 「执行/补跑网关日报」→ `python build_gateway_daily_report.py`
- 「执行/补跑网关周报」→ `python build_gateway_daily_report.py --week-end <上周日>`
- 「打开网关日报」→ 打开本目录 `index.html`
