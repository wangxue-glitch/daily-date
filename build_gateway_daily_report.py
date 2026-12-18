# -*- coding: utf-8 -*-
"""生成支付/打款网关日/周报静态站（ID+PH）。

六类：
1) 网关维度  2) 支付网关+支付方式  3) 网关账号
4) 打款错误码(FAILED=status90 + 回调MSG)  5) 网关账号结算金额(对账结果汇总文件；周报暂空)
6) 业务维度（支付/打款 app_channel_id = t_pay_channel / t_fund_channel）

用法：
  python build_gateway_daily_report.py
  python build_gateway_daily_report.py --date 2026-12-12
  python build_gateway_daily_report.py --week 2026-12-07:2026-12-13
  python build_gateway_daily_report.py --week-end 2026-12-13
"""
from __future__ import annotations

import argparse
import csv
import html
import importlib.util
import json
import os
import re
import sys
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
COUNTRY_IDS = (1, 3)  # 1=印尼 3=菲律宾
COUNTRY_NAME = {1: "ID", 3: "PH"}
JISDOR_FALLBACK = {"2026-12-01": 18392}
PHP_PER_USD_FALLBACK = 58.50  # 菲律宾；可 --php-fx 覆盖


def _load_local_config() -> dict:
    cfg_path = HERE / "config.local.json"
    if not cfg_path.exists():
        return {}
    try:
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise SystemExit(f"读取 config.local.json 失败: {e}")


def _resolve_paths() -> tuple[Path, Path, Path]:
    """ROOT / SETTLE_DIR / superset_query.py

    优先级：环境变量 > config.local.json > 默认（脚本目录 / 同机常见路径 / deps）。
    """
    cfg = _load_local_config()
    root = Path(
        os.environ.get("GATEWAY_REPORT_ROOT")
        or cfg.get("root")
        or HERE
    ).expanduser()
    settle = Path(
        os.environ.get("GATEWAY_SETTLE_DIR")
        or cfg.get("settle_dir")
        or (Path.home() / "Desktop" / "对账重要文件" / "对账结果汇总")
    ).expanduser()
    skill_candidates = []
    env_skill = os.environ.get("GATEWAY_SUPERSET_QUERY")
    if env_skill:
        skill_candidates.append(Path(env_skill))
    if cfg.get("superset_query"):
        skill_candidates.append(Path(cfg["superset_query"]))
    skill_candidates.extend(
        [
            HERE / "deps" / "query-superset" / "scripts" / "superset_query.py",
            Path.home() / ".cursor" / "skills" / "query-superset" / "scripts" / "superset_query.py",
        ]
    )
    skill = next((p.expanduser() for p in skill_candidates if p.expanduser().exists()), None)
    if skill is None:
        raise SystemExit(
            "找不到 superset_query.py。请在本机配置 Cursor skill，"
            "或保留 deps/query-superset，或在 config.local.json 写 superset_query。"
        )
    return root, settle, skill


ROOT, SETTLE_DIR, _SUPERSET_QUERY = _resolve_paths()
spec = importlib.util.spec_from_file_location("sq", _SUPERSET_QUERY)
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
assert spec.loader is not None
spec.loader.exec_module(mod)


def run_sql(sql: str) -> list[dict]:
    return list(mod.get_client().query(sql, max_retries=2, timeout=600))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="网关日/周报静态站生成")
    p.add_argument("--date", help="日报日 YYYY-MM-DD（默认昨天；与 --week 互斥）")
    p.add_argument(
        "--week",
        help="周报闭区间 YYYY-MM-DD:YYYY-MM-DD（如 2026-12-07:2026-12-13）",
    )
    p.add_argument(
        "--week-end",
        help="周报末日 YYYY-MM-DD；自动取其所在周一～该日（常为周日）",
    )
    p.add_argument("--jisdor", type=float, help="当月1日 JISDOR；默认自动/兜底")
    p.add_argument("--php-fx", type=float, default=PHP_PER_USD_FALLBACK, help="PHP per 1 USD")
    return p.parse_args()


def report_day(args: argparse.Namespace) -> date:
    if args.date:
        return datetime.strptime(args.date, "%Y-%m-%d").date()
    return date.today() - timedelta(days=1)


def parse_week_range(args: argparse.Namespace) -> tuple[date, date] | None:
    if args.week:
        raw = args.week.replace(",", ":").replace("～", ":").replace("~", ":")
        parts = [x.strip() for x in raw.split(":") if x.strip()]
        if len(parts) != 2:
            raise SystemExit("--week 格式应为 YYYY-MM-DD:YYYY-MM-DD")
        d0 = datetime.strptime(parts[0], "%Y-%m-%d").date()
        d1 = datetime.strptime(parts[1], "%Y-%m-%d").date()
        if d1 < d0:
            raise SystemExit("--week 结束日不能早于开始日")
        return d0, d1
    if args.week_end:
        d1 = datetime.strptime(args.week_end, "%Y-%m-%d").date()
        d0 = d1 - timedelta(days=d1.weekday())  # Monday
        return d0, d1
    return None


def fetch_jisdor(d0: date, override: float | None) -> float:
    if override:
        return float(override)
    month1 = d0.replace(day=1)
    key = month1.isoformat()
    try:
        url = "https://www.bi.go.id/en/statistik/informasi-kurs/jisdor/default.aspx"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        html_text = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "ignore")
        pat = rf"1\s+December\s+{month1.year}.*?Rp\s*([0-9]{{1,3}}(?:,[0-9]{{3}})*)"
        m = re.search(pat, html_text, re.I | re.S)
        if m:
            return float(m.group(1).replace(",", ""))
    except Exception as e:
        print(f"jisdor fetch warn: {type(e).__name__}: {e}", flush=True)
    if key in JISDOR_FALLBACK:
        return float(JISDOR_FALLBACK[key])
    raise SystemExit(f"缺少 {key} JISDOR，请传 --jisdor")


def window_range_ms(d_start: date, d_end: date) -> tuple[str, str]:
    """闭区间 [d_start, d_end] → [start 00:00, end+1 00:00) Asia/Shanghai。"""
    d1 = d_end + timedelta(days=1)
    t0 = f"CAST(to_unixtime(TIMESTAMP '{d_start.isoformat()} 00:00:00 Asia/Shanghai') * 1000 AS BIGINT)"
    t1 = f"CAST(to_unixtime(TIMESTAMP '{d1.isoformat()} 00:00:00 Asia/Shanghai') * 1000 AS BIGINT)"
    return t0, t1


def window_ms(d0: date) -> tuple[str, str]:
    return window_range_ms(d0, d0)


def to_usd(amount: float, country_id: int, jisdor: float, php_fx: float) -> float:
    if country_id == 3:
        return amount / php_fx if php_fx else 0.0
    return amount / jisdor if jisdor else 0.0


def fnum(v) -> float:
    try:
        return float(v or 0)
    except Exception:
        return 0.0


def inum(v) -> int:
    return int(fnum(v))


def query_pay_gateway(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  pay.country_id,
  pay.pay_method_id AS method_id,
  coalesce(m.name, cast(pay.pay_method_id AS varchar)) AS method_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN pay.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN pay.status = 100 THEN pay.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_pay.platform_pay_db.t_unified_pay pay
LEFT JOIN mysql_line8_platform_pay.platform_pay_db.t_pay_method m
  ON m.id = pay.pay_method_id
WHERE pay.country_id IN (1, 3)
  AND pay.create_time >= {t0} AND pay.create_time < {t1}
GROUP BY pay.country_id, pay.pay_method_id, coalesce(m.name, cast(pay.pay_method_id AS varchar))
"""
    return run_sql(sql)


def query_fund_gateway(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  f.country_id,
  f.fund_method_id AS method_id,
  coalesce(m.name, cast(f.fund_method_id AS varchar)) AS method_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN f.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN f.status = 100 THEN f.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_fund.platform_fund_db.t_unified_fund f
LEFT JOIN mysql_line8_platform_fund.platform_fund_db.t_fund_method m
  ON m.id = f.fund_method_id
WHERE f.country_id IN (1, 3)
  AND f.create_time >= {t0} AND f.create_time < {t1}
GROUP BY f.country_id, f.fund_method_id, coalesce(m.name, cast(f.fund_method_id AS varchar))
"""
    return run_sql(sql)


def query_pay_method_sub(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  pay.country_id,
  pay.pay_method_id AS method_id,
  coalesce(m.name, cast(pay.pay_method_id AS varchar)) AS method_name,
  pay.pay_method_sub_id AS sub_id,
  coalesce(s.name, cast(pay.pay_method_sub_id AS varchar)) AS sub_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN pay.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN pay.status = 100 THEN pay.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_pay.platform_pay_db.t_unified_pay pay
LEFT JOIN mysql_line8_platform_pay.platform_pay_db.t_pay_method m ON m.id = pay.pay_method_id
LEFT JOIN mysql_line8_platform_pay.platform_pay_db.t_pay_sub_method s ON s.id = pay.pay_method_sub_id
WHERE pay.country_id IN (1, 3)
  AND pay.create_time >= {t0} AND pay.create_time < {t1}
GROUP BY 1,2,3,4,5
"""
    return run_sql(sql)


def query_pay_account(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  pay.country_id,
  pay.credit_account_id AS acct_id,
  coalesce(a.name, cast(pay.credit_account_id AS varchar)) AS acct_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN pay.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN pay.status = 100 THEN pay.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_pay.platform_pay_db.t_unified_pay pay
LEFT JOIN mysql_line8_platform_pay.platform_pay_db.t_pay_method_account a
  ON a.id = pay.credit_account_id
WHERE pay.country_id IN (1, 3)
  AND pay.create_time >= {t0} AND pay.create_time < {t1}
GROUP BY 1,2,3
"""
    return run_sql(sql)


def query_fund_account(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  f.country_id,
  f.debit_account_id AS acct_id,
  coalesce(a.name, cast(f.debit_account_id AS varchar)) AS acct_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN f.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN f.status = 100 THEN f.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_fund.platform_fund_db.t_unified_fund f
LEFT JOIN mysql_line8_platform_fund.platform_fund_db.t_fund_method_account a
  ON a.id = f.debit_account_id
WHERE f.country_id IN (1, 3)
  AND f.create_time >= {t0} AND f.create_time < {t1}
GROUP BY 1,2,3
"""
    return run_sql(sql)


def query_pay_business(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  pay.country_id,
  pay.app_channel_id AS biz_id,
  coalesce(ch.name, cast(pay.app_channel_id AS varchar), '未填业务') AS biz_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN pay.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN pay.status = 100 THEN pay.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_pay.platform_pay_db.t_unified_pay pay
LEFT JOIN mysql_line8_platform_pay.platform_pay_db.t_pay_channel ch
  ON ch.id = pay.app_channel_id
WHERE pay.country_id IN (1, 3)
  AND pay.create_time >= {t0} AND pay.create_time < {t1}
GROUP BY 1,2,3
"""
    return run_sql(sql)


def query_fund_business(t0: str, t1: str) -> list[dict]:
    sql = f"""
SELECT
  f.country_id,
  f.app_channel_id AS biz_id,
  coalesce(ch.name, cast(f.app_channel_id AS varchar), '未填业务') AS biz_name,
  COUNT(*) AS create_cnt,
  SUM(CASE WHEN f.status = 100 THEN 1 ELSE 0 END) AS success_cnt,
  SUM(CASE WHEN f.status = 100 THEN f.amount ELSE 0 END) AS success_amount
FROM mysql_line8_platform_fund.platform_fund_db.t_unified_fund f
LEFT JOIN mysql_line8_platform_fund.platform_fund_db.t_fund_channel ch
  ON ch.id = f.app_channel_id
WHERE f.country_id IN (1, 3)
  AND f.create_time >= {t0} AND f.create_time < {t1}
GROUP BY 1,2,3
"""
    return run_sql(sql)


def query_fund_errors(t0: str, t1: str) -> list[dict]:
    # FAILED 口径：status=90；MSG 优先第三方/平台回调文案
    sql = f"""
SELECT
  f.country_id,
  f.fund_method_id AS method_id,
  coalesce(m.name, cast(f.fund_method_id AS varchar)) AS method_name,
  coalesce(
    nullif(trim(fc.third_error_msg), ''),
    nullif(trim(fc.platform_error_msg), ''),
    nullif(trim(f.query_remark), ''),
    nullif(trim(f.remark), ''),
    'FAILED'
  ) AS error_msg,
  COUNT(*) AS fail_cnt
FROM mysql_line8_platform_fund.platform_fund_db.t_unified_fund f
LEFT JOIN mysql_line8_platform_fund.platform_fund_db.t_fund_method m
  ON m.id = f.fund_method_id
LEFT JOIN mysql_line8_platform_fund.platform_fund_db.t_fund_failed_code_msg fc
  ON fc.unified_fund_id = f.id
WHERE f.country_id IN (1, 3)
  AND f.status = 90
  AND f.create_time >= {t0} AND f.create_time < {t1}
GROUP BY 1,2,3,4
"""
    return run_sql(sql)


def load_settlement(d0: date, jisdor: float, php_fx: float) -> dict:
    tag = d0.strftime("%Y%m%d")
    path = SETTLE_DIR / f"网关账号账单汇总_最新日_{tag}.csv"
    out = {"file": str(path), "exists": path.exists(), "rows": []}
    if not path.exists():
        return out
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            ccy = (r.get("币种") or "IDR").upper()
            amt = fnum(r.get("总金额"))
            if ccy == "PHP":
                usd = amt / php_fx
            elif ccy == "USD":
                usd = amt
            else:
                usd = amt / jisdor
            out["rows"].append(
                {
                    "side": r.get("支付/打款") or "",
                    "channel": r.get("渠道") or "",
                    "gateway_account": r.get("网关账号") or "",
                    "mid_account": r.get("中台账号") or "",
                    "bill_day": r.get("最新账单日") or "",
                    "currency": ccy,
                    "count": inum(r.get("总笔数")),
                    "amount": amt,
                    "amount_usd": round(usd, 2),
                }
            )
    out["rows"].sort(key=lambda x: -x["amount_usd"])
    return out


def enrich_metric_rows(rows: list[dict], kind: str, jisdor: float, php_fx: float) -> list[dict]:
    enriched = []
    for r in rows:
        cid = inum(r.get("country_id"))
        create = inum(r.get("create_cnt"))
        success = inum(r.get("success_cnt"))
        samount = fnum(r.get("success_amount"))
        enriched.append(
            {
                "kind": kind,
                "country_id": cid,
                "country": COUNTRY_NAME.get(cid, str(cid)),
                "method_id": r.get("method_id"),
                "method_name": r.get("method_name"),
                "sub_id": r.get("sub_id"),
                "sub_name": r.get("sub_name"),
                "acct_id": r.get("acct_id"),
                "acct_name": r.get("acct_name"),
                "biz_id": r.get("biz_id"),
                "biz_name": r.get("biz_name"),
                "create_cnt": create,
                "success_cnt": success,
                "success_amount": samount,
                "success_amount_usd": round(to_usd(samount, cid, jisdor, php_fx), 2),
                "success_rate": round(success / create * 100, 2) if create else None,
            }
        )
    enriched.sort(key=lambda x: (-x["success_amount_usd"], -x["create_cnt"]))
    return enriched


def total_of(rows: list[dict]) -> dict:
    c = sum(r["create_cnt"] for r in rows)
    s = sum(r["success_cnt"] for r in rows)
    u = sum(r["success_amount_usd"] for r in rows)
    return {
        "create_cnt": c,
        "success_cnt": s,
        "success_amount_usd": round(u, 2),
        "success_rate": round(s / c * 100, 2) if c else None,
    }


def prev_month_same_weekday(d0: date) -> date:
    """同比基期：上月同星期几（固定回退 28 天，保证周几一致）。"""
    return d0 - timedelta(days=28)


def pct_change(cur: float | None, base: float | None) -> float | None:
    if cur is None or base is None:
        return None
    if base == 0:
        return None if cur == 0 else 100.0
    return round((cur - base) / abs(base) * 100, 2)


def pp_change(cur: float | None, base: float | None) -> float | None:
    if cur is None or base is None:
        return None
    return round(cur - base, 2)


def trend_from_pct(pct: float | None) -> str:
    """量级方向：up=上升 down=下降 flat=持平（着色另用 delta_cls）。"""
    if pct is None:
        return "na"
    if abs(pct) < 8:
        return "flat"
    return "up" if pct > 0 else "down"


def attach_metric_cmp(rows: list[dict], prev_map: dict, mom_map: dict, key_fn) -> None:
    for r in rows:
        k = key_fn(r)
        p = prev_map.get(k)
        m = mom_map.get(k)
        pc = inum(p["create_cnt"]) if p else None
        mc = inum(m["create_cnt"]) if m else None
        pr = p.get("success_rate") if p else None
        mr = m.get("success_rate") if m else None
        r["create_dod_pct"] = pct_change(r["create_cnt"], pc)
        r["create_mom_pct"] = pct_change(r["create_cnt"], mc)
        r["create_prev"] = pc
        r["create_mom"] = mc
        r["sr_dod_pp"] = pp_change(r.get("success_rate"), pr)
        r["sr_mom_pp"] = pp_change(r.get("success_rate"), mr)
        r["sr_prev"] = pr
        r["sr_mom"] = mr


def index_rows(rows: list[dict], key_fn) -> dict:
    return {key_fn(r): r for r in rows}


def gw_key(r: dict):
    return (r.get("kind"), inum(r.get("country_id")), inum(r.get("method_id")))


def sub_key(r: dict):
    return (inum(r.get("country_id")), inum(r.get("method_id")), inum(r.get("sub_id")))


def acct_key(r: dict):
    return (r.get("kind"), inum(r.get("country_id")), inum(r.get("acct_id")))


def biz_key(r: dict):
    return (r.get("kind"), inum(r.get("country_id")), inum(r.get("biz_id")))


def err_key(r: dict):
    return (inum(r.get("country_id")), inum(r.get("method_id")), str(r.get("error_msg") or ""))


def settle_key(r: dict):
    return (
        str(r.get("side") or ""),
        str(r.get("gateway_account") or ""),
        str(r.get("mid_account") or ""),
    )


def build_errors(errs_raw: list[dict]) -> list[dict]:
    by_method = defaultdict(int)
    for r in errs_raw:
        by_method[(inum(r["country_id"]), inum(r["method_id"]))] += inum(r["fail_cnt"])
    errors = []
    for r in errs_raw:
        cid = inum(r["country_id"])
        mid = inum(r["method_id"])
        fc = inum(r["fail_cnt"])
        tot = by_method[(cid, mid)] or 1
        errors.append(
            {
                "country_id": cid,
                "country": COUNTRY_NAME.get(cid, str(cid)),
                "method_id": mid,
                "method_name": r.get("method_name"),
                "error_msg": r.get("error_msg") or "FAILED",
                "fail_cnt": fc,
                "share_pct": round(fc / tot * 100, 2),
            }
        )
    errors.sort(key=lambda x: -x["fail_cnt"])
    return errors


def load_business_range(
    d_start: date, d_end: date, jisdor: float, php_fx: float, *, label: str
) -> list[dict]:
    t0, t1 = window_range_ms(d_start, d_end)
    print(f"  query {label} business...", flush=True)
    pay_biz = enrich_metric_rows(query_pay_business(t0, t1), "pay", jisdor, php_fx)
    fund_biz = enrich_metric_rows(query_fund_business(t0, t1), "fund", jisdor, php_fx)
    rows = pay_biz + fund_biz
    rows.sort(key=lambda x: -x["success_amount_usd"])
    return rows


def load_business(d0: date, jisdor: float, php_fx: float, *, label: str) -> list[dict]:
    return load_business_range(d0, d0, jisdor, php_fx, label=label)


def empty_settlement() -> dict:
    return {"file": "", "exists": False, "rows": []}


def query_metric_bundle(
    d_start: date, d_end: date, jisdor: float, php_fx: float, *, label: str, with_settle: bool
) -> dict:
    t0, t1 = window_range_ms(d_start, d_end)
    print(f"  query {label} pay/fund gateway...", flush=True)
    pay_gw = enrich_metric_rows(query_pay_gateway(t0, t1), "pay", jisdor, php_fx)
    fund_gw = enrich_metric_rows(query_fund_gateway(t0, t1), "fund", jisdor, php_fx)
    print(f"  query {label} method+sub / accounts / errors...", flush=True)
    pay_sub = enrich_metric_rows(query_pay_method_sub(t0, t1), "pay", jisdor, php_fx)
    pay_acct = enrich_metric_rows(query_pay_account(t0, t1), "pay", jisdor, php_fx)
    fund_acct = enrich_metric_rows(query_fund_account(t0, t1), "fund", jisdor, php_fx)
    errors = build_errors(query_fund_errors(t0, t1))
    biz_rows = load_business_range(d_start, d_end, jisdor, php_fx, label=label)
    settle = load_settlement(d_end, jisdor, php_fx) if with_settle else empty_settlement()
    gateway_rows = pay_gw + fund_gw
    gateway_rows.sort(key=lambda x: -x["success_amount_usd"])
    acct_rows = pay_acct + fund_acct
    acct_rows.sort(key=lambda x: -x["success_amount_usd"])
    return {
        "gateway": gateway_rows,
        "pay_method_sub": pay_sub,
        "accounts": acct_rows,
        "business": biz_rows,
        "fund_errors": errors,
        "settlement": settle,
    }


def fetch_day_bundle(
    d0: date, jisdor: float, php_fx: float, *, label: str, allow_snapshot: bool = True
) -> dict:
    """对比日优先读已落盘 data.json；报告日应 allow_snapshot=False 强制现查。"""
    snap = ROOT / "days" / d0.isoformat() / "data.json"
    if allow_snapshot and snap.exists():
        try:
            raw = json.loads(snap.read_text(encoding="utf-8"))
            if raw.get("gateway") and raw.get("pay_method_sub") and raw.get("accounts"):
                print(f"  reuse snapshot {d0}", flush=True)
                biz_rows = (raw.get("business") or {}).get("rows")
                if not biz_rows:
                    biz_rows = load_business(d0, jisdor, php_fx, label=label)
                return {
                    "gateway": raw["gateway"]["rows"],
                    "pay_method_sub": raw["pay_method_sub"]["rows"],
                    "accounts": raw["accounts"]["rows"],
                    "business": biz_rows,
                    "fund_errors": raw.get("fund_errors", {}).get("rows", []),
                    "settlement": raw.get("settlement")
                    or load_settlement(d0, jisdor, php_fx),
                }
        except Exception as e:
            print(f"  snapshot warn {d0}: {e}", flush=True)

    return query_metric_bundle(d0, d0, jisdor, php_fx, label=label, with_settle=True)


def fetch_week_bundle(
    d_start: date, d_end: date, jisdor: float, php_fx: float, *, label: str
) -> dict:
    snap = ROOT / "weeks" / f"{d_start.isoformat()}_{d_end.isoformat()}" / "data.json"
    if snap.exists() and label != "W0":
        try:
            raw = json.loads(snap.read_text(encoding="utf-8"))
            if raw.get("gateway") and raw.get("pay_method_sub") and raw.get("accounts"):
                print(f"  reuse week snapshot {d_start}~{d_end}", flush=True)
                return {
                    "gateway": raw["gateway"]["rows"],
                    "pay_method_sub": raw["pay_method_sub"]["rows"],
                    "accounts": raw["accounts"]["rows"],
                    "business": (raw.get("business") or {}).get("rows") or [],
                    "fund_errors": raw.get("fund_errors", {}).get("rows", []),
                    "settlement": raw.get("settlement") or empty_settlement(),
                }
        except Exception as e:
            print(f"  week snapshot warn {d_start}~{d_end}: {e}", flush=True)
    return query_metric_bundle(
        d_start, d_end, jisdor, php_fx, label=label, with_settle=False
    )


def attach_error_cmp(rows: list[dict], prev_map: dict) -> None:
    for r in rows:
        p = prev_map.get(err_key(r))
        prev_cnt = inum(p["fail_cnt"]) if p else None
        r["fail_prev"] = prev_cnt
        r["fail_dod_delta"] = None if prev_cnt is None else r["fail_cnt"] - prev_cnt
        r["fail_dod_pct"] = pct_change(r["fail_cnt"], prev_cnt)
        r["fail_trend"] = trend_from_pct(r["fail_dod_pct"])


def attach_settle_cmp(rows: list[dict], prev_map: dict, mom_map: dict) -> None:
    for r in rows:
        p = prev_map.get(settle_key(r))
        m = mom_map.get(settle_key(r))
        pc = inum(p["count"]) if p else None
        mc = inum(m["count"]) if m else None
        pu = fnum(p["amount_usd"]) if p else None
        mu = fnum(m["amount_usd"]) if m else None
        r["count_prev"] = pc
        r["count_mom"] = mc
        r["count_dod_pct"] = pct_change(r["count"], pc)
        r["count_mom_pct"] = pct_change(r["count"], mc)
        r["amount_prev_usd"] = pu
        r["amount_mom_usd"] = mu
        r["amount_dod_pct"] = pct_change(r["amount_usd"], pu)
        r["amount_mom_pct"] = pct_change(r["amount_usd"], mu)


def summarize_metric_section(
    title: str, rows: list[dict], *, min_create: int = 80
) -> dict:
    alerts = []
    notes = []
    for r in rows:
        create = inum(r.get("create_cnt"))
        if create < min_create:
            continue
        name = (
            f"{r.get('country','')}·"
            f"{r.get('biz_name') or r.get('method_name') or r.get('acct_name') or r.get('acct_id')}"
        )
        if r.get("sub_name"):
            name += f"/{r['sub_name']}"
        kind = "支付" if r.get("kind") == "pay" else ("打款" if r.get("kind") == "fund" else "")
        label = f"{kind} {name}".strip()

        dod_c = r.get("create_dod_pct")
        mom_c = r.get("create_mom_pct")
        dod_sr = r.get("sr_dod_pp")
        mom_sr = r.get("sr_mom_pp")

        if dod_sr is not None and dod_sr <= -3:
            alerts.append(f"{label} 成功率环比 {dod_sr:+.1f}pp（今日 {r.get('success_rate')}%）")
        if dod_c is not None and abs(dod_c) >= 30 and abs(create - inum(r.get("create_prev") or 0)) >= 100:
            alerts.append(f"{label} 创单环比 {dod_c:+.1f}%（{create:,}）")
        if mom_sr is not None and mom_sr <= -5 and create >= 200:
            alerts.append(f"{label} 成功率同比 {mom_sr:+.1f}pp")
        if mom_c is not None and abs(mom_c) >= 50 and create >= 200:
            notes.append(f"{label} 创单同比 {mom_c:+.1f}%（量级变化大，需结合业务确认）")

    lines = alerts + notes
    if not lines:
        return {
            "level": "ok",
            "text": f"{title}：未发现明显异常波动（创单≥{min_create} 样本；阈值成功率环比≤-3pp / 创单环比|≥30%）。",
            "alerts": [],
        }
    level = "warn" if alerts else "info"
    text = f"{title}：发现 {len(alerts)} 条告警" + (f"、{len(notes)} 条提示" if notes else "") + "。"
    return {"level": level, "text": text, "alerts": lines}


def summarize_errors(rows: list[dict]) -> dict:
    alerts = []
    for r in rows:
        pct = r.get("fail_dod_pct")
        delta = r.get("fail_dod_delta")
        fc = inum(r.get("fail_cnt"))
        if pct is None or delta is None:
            continue
        if pct >= 50 and fc >= 20:
            alerts.append(
                f"{r.get('country')}·{r.get('method_name')}「{(r.get('error_msg') or '')[:60]}」"
                f" 失败笔数环比 {pct:+.1f}%（{fc:,}，昨日 {inum(r.get('fail_prev') or 0):,}）"
            )
        elif delta >= 30 and fc >= 30:
            alerts.append(
                f"{r.get('country')}·{r.get('method_name')} 失败笔数较昨日 +{delta}（今日 {fc:,}）"
            )
    if not alerts:
        return {
            "level": "ok",
            "text": "打款错误码：较昨日未发现明显放大的失败码（阈值环比≥+50%且≥20笔）。",
            "alerts": [],
        }
    return {
        "level": "warn",
        "text": f"打款错误码：{len(alerts)} 个错误码失败量级环比放大。",
        "alerts": alerts,
    }


def summarize_settle(settle: dict) -> dict:
    if not settle.get("exists"):
        return {
            "level": "info",
            "text": "账号结算金额：当日汇总文件缺失，无法做环比/同比与波动判断。",
            "alerts": [],
        }
    alerts = []
    for r in settle.get("rows", []):
        name = f"{r.get('side')}·{r.get('gateway_account')}"
        for field, label in (("count_dod_pct", "笔数环比"), ("amount_dod_pct", "金额环比"),
                             ("count_mom_pct", "笔数同比"), ("amount_mom_pct", "金额同比")):
            pct = r.get(field)
            if pct is None:
                continue
            if abs(pct) >= 35 and (inum(r.get("count")) >= 50 or fnum(r.get("amount_usd")) >= 10000):
                alerts.append(f"{name} {label} {pct:+.1f}%")
    if not alerts:
        return {
            "level": "ok",
            "text": "账号结算金额：相对昨日/上月同星期几未发现 |≥35%| 的显著波动。",
            "alerts": [],
        }
    return {
        "level": "warn",
        "text": f"账号结算金额：{len(alerts)} 项量级波动偏大。",
        "alerts": alerts,
    }


def attach_all_cmp(cur: dict, prev: dict, mom: dict) -> None:
    attach_metric_cmp(cur["gateway"], index_rows(prev["gateway"], gw_key), index_rows(mom["gateway"], gw_key), gw_key)
    attach_metric_cmp(
        cur["pay_method_sub"],
        index_rows(prev["pay_method_sub"], sub_key),
        index_rows(mom["pay_method_sub"], sub_key),
        sub_key,
    )
    attach_metric_cmp(
        cur["accounts"],
        index_rows(prev["accounts"], acct_key),
        index_rows(mom["accounts"], acct_key),
        acct_key,
    )
    attach_metric_cmp(
        cur["business"],
        index_rows(prev.get("business") or [], biz_key),
        index_rows(mom.get("business") or [], biz_key),
        biz_key,
    )
    attach_error_cmp(cur["fund_errors"], index_rows(prev["fund_errors"], err_key))
    attach_settle_cmp(
        cur["settlement"].get("rows", []),
        index_rows(prev["settlement"].get("rows", []), settle_key),
        index_rows(mom["settlement"].get("rows", []), settle_key),
    )


def package_payload(
    *,
    period: str,
    report_date: str,
    compare: dict,
    window: str,
    jisdor: float,
    jisdor_as_of: str,
    php_fx: float,
    cur: dict,
    min_create: int,
) -> dict:
    summaries = {
        "gateway": summarize_metric_section("网关维度", cur["gateway"], min_create=min_create),
        "pay_method_sub": summarize_metric_section(
            "支付网关+方式", cur["pay_method_sub"], min_create=max(50, min_create // 2)
        ),
        "accounts": summarize_metric_section(
            "网关账号", cur["accounts"], min_create=max(50, min_create // 2)
        ),
        "business": summarize_metric_section(
            "业务维度", cur["business"], min_create=max(50, min_create // 2)
        ),
        "fund_errors": summarize_errors(cur["fund_errors"]),
        "settlement": summarize_settle(cur["settlement"]),
    }
    return {
        "period": period,
        "report_date": report_date,
        "compare": compare,
        "window": window,
        "jisdor": jisdor,
        "jisdor_as_of": jisdor_as_of,
        "php_per_usd": php_fx,
        "gateway": {"rows": cur["gateway"], "total": total_of(cur["gateway"])},
        "pay_method_sub": {"rows": cur["pay_method_sub"], "total": total_of(cur["pay_method_sub"])},
        "accounts": {"rows": cur["accounts"], "total": total_of(cur["accounts"])},
        "business": {"rows": cur["business"], "total": total_of(cur["business"])},
        "fund_errors": {"rows": cur["fund_errors"]},
        "settlement": cur["settlement"],
        "summaries": summaries,
    }


def build_payload(d0: date, jisdor: float, php_fx: float) -> dict:
    d_prev = d0 - timedelta(days=1)
    d_mom = prev_month_same_weekday(d0)
    # 同比基期所在月用该月1日汇率兜底；没有则沿用本月
    jisdor_mom = JISDOR_FALLBACK.get(d_mom.replace(day=1).isoformat(), jisdor)

    print(f"fetch day bundle {d0} (report)...", flush=True)
    cur = fetch_day_bundle(d0, jisdor, php_fx, label="D0", allow_snapshot=False)
    print(f"fetch day bundle {d_prev} (环比)...", flush=True)
    prev = fetch_day_bundle(d_prev, jisdor, php_fx, label="D-1", allow_snapshot=True)
    print(f"fetch day bundle {d_mom} (同比)...", flush=True)
    mom = fetch_day_bundle(d_mom, jisdor_mom, php_fx, label="MoM", allow_snapshot=True)
    attach_all_cmp(cur, prev, mom)

    return package_payload(
        period="day",
        report_date=d0.isoformat(),
        compare={"dod_date": d_prev.isoformat(), "mom_date": d_mom.isoformat()},
        window=f"{d0.isoformat()} 00:00 ~ {(d0 + timedelta(days=1)).isoformat()} 00:00 Asia/Shanghai",
        jisdor=jisdor,
        jisdor_as_of=d0.replace(day=1).isoformat(),
        php_fx=php_fx,
        cur=cur,
        min_create=80,
    )


def fmt_range(d0: date, d1: date) -> str:
    return f"{d0.isoformat()}～{d1.isoformat()}"


def build_week_payload(d_start: date, d_end: date, jisdor: float, php_fx: float) -> dict:
    # 环比=上一自然周（同长度平移 7 天）；同比=上月同星期周（平移 28 天）
    span = (d_end - d_start).days
    prev_start = d_start - timedelta(days=7)
    prev_end = prev_start + timedelta(days=span)
    mom_start = d_start - timedelta(days=28)
    mom_end = mom_start + timedelta(days=span)
    jisdor_mom = JISDOR_FALLBACK.get(mom_end.replace(day=1).isoformat(), jisdor)

    print(f"fetch week bundle {fmt_range(d_start, d_end)} (report)...", flush=True)
    cur = fetch_week_bundle(d_start, d_end, jisdor, php_fx, label="W0")
    print(f"fetch week bundle {fmt_range(prev_start, prev_end)} (环比上周)...", flush=True)
    prev = fetch_week_bundle(prev_start, prev_end, jisdor, php_fx, label="W-1")
    print(f"fetch week bundle {fmt_range(mom_start, mom_end)} (同比上月同星期周)...", flush=True)
    mom = fetch_week_bundle(mom_start, mom_end, jisdor_mom, php_fx, label="W-MoM")
    attach_all_cmp(cur, prev, mom)

    return package_payload(
        period="week",
        report_date=fmt_range(d_start, d_end),
        compare={
            "dod_date": fmt_range(prev_start, prev_end),
            "mom_date": fmt_range(mom_start, mom_end),
            "wow_start": prev_start.isoformat(),
            "wow_end": prev_end.isoformat(),
            "mom_start": mom_start.isoformat(),
            "mom_end": mom_end.isoformat(),
        },
        window=f"{d_start.isoformat()} 00:00 ~ {(d_end + timedelta(days=1)).isoformat()} 00:00 Asia/Shanghai",
        jisdor=jisdor,
        jisdor_as_of=d_end.replace(day=1).isoformat(),
        php_fx=php_fx,
        cur=cur,
        min_create=400,
    )


def esc(s) -> str:
    return html.escape("" if s is None else str(s))


def fmt_int(n) -> str:
    return f"{int(n):,}"


def fmt_usd(n) -> str:
    return f"{float(n):,.2f}"


def fmt_rate(n) -> str:
    return "—" if n is None else f"{float(n):.2f}%"


def fmt_pct_delta(n) -> str:
    return "—" if n is None else f"{float(n):+.1f}%"


def fmt_pp_delta(n) -> str:
    return "—" if n is None else f"{float(n):+.1f}pp"


def delta_cls(n, *, up_bad: bool = False) -> str:
    if n is None:
        return "na"
    if abs(float(n)) < 0.05:
        return "flat"
    positive = float(n) > 0
    # up_bad：上涨标红（失败量）；否则上涨绿、下跌红
    if up_bad:
        return "down" if positive else "up"
    return "up" if positive else "down"


def cell_with_cmp(main_html: str, dod_html: str, mom_html: str, dod_cls: str, mom_cls: str) -> str:
    return (
        f'<td class="num cmp-cell">{main_html}'
        f'<div class="cmp"><span class="delta {dod_cls}">环比 {dod_html}</span>'
        f'<span class="delta {mom_cls}">同比 {mom_html}</span></div></td>'
    )


def insight_box(summary: dict | None, *, preview: int = 10) -> str:
    if not summary:
        return ""
    level = summary.get("level") or "ok"
    alerts = summary.get("alerts") or []
    head = alerts[:preview]
    rest = alerts[preview:]
    head_html = "".join(f"<li>{esc(x)}</li>" for x in head)
    body = f"<ul class='insight-list'>{head_html}</ul>" if head else ""
    if rest:
        rest_html = "".join(f"<li>{esc(x)}</li>" for x in rest)
        body += (
            f"<details class='insight-more'>"
            f"<summary>展开全部（另 {len(rest)} 条）</summary>"
            f"<ul class='insight-list'>{rest_html}</ul>"
            f"</details>"
        )
    return (
        f'<div class="insight {esc(level)}"><div class="insight-title">波动总结</div>'
        f'<div class="insight-text">{esc(summary.get("text"))}</div>{body}</div>'
    )


def render_day_html(payload: dict) -> str:
    d = payload["report_date"]
    period = payload.get("period") or "day"
    is_week = period == "week"
    title_kind = "周报" if is_week else "日报"
    cmp_meta = payload.get("compare") or {}
    dod_d = cmp_meta.get("dod_date") or ("上周" if is_week else "昨日")
    mom_d = cmp_meta.get("mom_date") or ("上月同星期周" if is_week else "上月同星期几")
    cmp_note = "上周 · 上月同星期周" if is_week else "上月同星期几"
    asset_prefix = "../../"
    gw = payload["gateway"]
    sub = payload["pay_method_sub"]
    acct = payload["accounts"]
    biz = payload.get("business") or {"rows": [], "total": total_of([])}
    err = payload["fund_errors"]
    settle = payload["settlement"]
    summaries = payload.get("summaries") or {}

    def rows_metric(rows, cols):
        parts = []
        for r in rows[:800]:
            kind = r.get("kind") or ""
            country = r.get("country") or ""
            gateway = r.get("method_name") or ""
            attrs = []
            if kind:
                attrs.append(f'data-kind="{esc(kind)}"')
            if country:
                attrs.append(f'data-country="{esc(country)}"')
            if gateway:
                attrs.append(f'data-gateway="{esc(gateway)}"')
            if "create_cnt" in r:
                attrs.append(f'data-create="{int(r.get("create_cnt") or 0)}"')
                attrs.append(f'data-success="{int(r.get("success_cnt") or 0)}"')
                attrs.append(f'data-usd="{float(r.get("success_amount_usd") or 0):.6f}"')
            parts.append(f'<tr {" ".join(attrs)}>')
            for c in cols:
                if c == "kind":
                    tag = "pay" if r["kind"] == "pay" else "fund"
                    label = "支付" if r["kind"] == "pay" else "打款"
                    parts.append(f'<td><span class="tag {tag}">{label}</span></td>')
                elif c == "country":
                    cls = "id" if r["country"] == "ID" else "ph"
                    parts.append(f'<td><span class="tag {cls}">{esc(r["country"])}</span></td>')
                elif c == "create_cnt_cmp":
                    parts.append(
                        cell_with_cmp(
                            fmt_int(r["create_cnt"]),
                            fmt_pct_delta(r.get("create_dod_pct")),
                            fmt_pct_delta(r.get("create_mom_pct")),
                            delta_cls(r.get("create_dod_pct")),
                            delta_cls(r.get("create_mom_pct")),
                        )
                    )
                elif c == "success_rate_cmp":
                    parts.append(
                        cell_with_cmp(
                            fmt_rate(r.get("success_rate")),
                            fmt_pp_delta(r.get("sr_dod_pp")),
                            fmt_pp_delta(r.get("sr_mom_pp")),
                            delta_cls(r.get("sr_dod_pp"), up_bad=False),
                            delta_cls(r.get("sr_mom_pp"), up_bad=False),
                        )
                    )
                elif c == "fail_cnt_cmp":
                    trend = r.get("fail_trend") or "na"
                    trend_map = {
                        "up": ("↑ 放大", "down"),   # 失败上升 → 红
                        "down": ("↓ 回落", "up"),  # 失败下降 → 绿
                        "flat": ("→ 持平", "flat"),
                        "na": ("—", "na"),
                    }
                    tlabel, tcls = trend_map.get(trend, ("—", "na"))
                    dod = r.get("fail_dod_pct")
                    delta = r.get("fail_dod_delta")
                    dod_txt = "—" if dod is None else f"{delta:+d} ({fmt_pct_delta(dod)})"
                    parts.append(
                        f'<td class="num cmp-cell">{fmt_int(r["fail_cnt"])}'
                        f'<div class="cmp"><span class="delta {delta_cls(dod, up_bad=True)}">较昨 {dod_txt}</span>'
                        f'<span class="delta {tcls}">{tlabel}</span></div></td>'
                    )
                elif c == "settle_count_cmp":
                    parts.append(
                        cell_with_cmp(
                            fmt_int(r["count"]),
                            fmt_pct_delta(r.get("count_dod_pct")),
                            fmt_pct_delta(r.get("count_mom_pct")),
                            delta_cls(r.get("count_dod_pct")),
                            delta_cls(r.get("count_mom_pct")),
                        )
                    )
                elif c == "settle_amount_cmp":
                    parts.append(
                        cell_with_cmp(
                            fmt_usd(r["amount_usd"]),
                            fmt_pct_delta(r.get("amount_dod_pct")),
                            fmt_pct_delta(r.get("amount_mom_pct")),
                            delta_cls(r.get("amount_dod_pct")),
                            delta_cls(r.get("amount_mom_pct")),
                        )
                    )
                elif c.endswith("_cnt") or c == "fail_cnt":
                    parts.append(f'<td class="num">{fmt_int(r[c])}</td>')
                elif c.endswith("_usd") or c == "amount_usd":
                    parts.append(f'<td class="num">{fmt_usd(r[c])}</td>')
                elif c == "success_rate" or c == "share_pct":
                    parts.append(f'<td class="num">{fmt_rate(r[c])}</td>')
                else:
                    parts.append(f"<td>{esc(r.get(c))}</td>")
            parts.append("</tr>")
        return "\n".join(parts)

    def toolbar(
        kind: bool = False,
        country: bool = True,
        gateway: bool = False,
        gateway_opts: list[str] | None = None,
        default_kind: str = "all",
    ) -> str:
        bits = ['<div class="toolbar">', '<span class="tb-label">筛选</span>']
        if kind:
            bits.append(
                '<label>类型 <select data-filter="kind">'
                f'<option value="all"{" selected" if default_kind == "all" else ""}>全部</option>'
                f'<option value="pay"{" selected" if default_kind == "pay" else ""}>仅支付</option>'
                f'<option value="fund"{" selected" if default_kind == "fund" else ""}>仅打款</option>'
                "</select></label>"
            )
        if country:
            bits.append(
                '<label>国家 <select data-filter="country">'
                '<option value="all" selected>全部</option>'
                '<option value="ID">ID</option>'
                '<option value="PH">PH</option>'
                "</select></label>"
            )
        if gateway:
            opts = ['<option value="all" selected>全部</option>']
            for name in gateway_opts or []:
                opts.append(f'<option value="{esc(name)}">{esc(name)}</option>')
            bits.append(
                '<label>网关 <select data-filter="gateway">'
                + "".join(opts)
                + "</select></label>"
            )
        bits.append('<span class="tb-hint">点击表头排序</span></div>')
        return "".join(bits)

    sub_gateways = sorted(
        {str(r.get("method_name") or "") for r in sub["rows"] if r.get("method_name")},
        key=lambda x: x.lower(),
    )

    tot = gw["total"]
    tot_row = (
        f'<tr class="total"><td colspan="3">TOTAL</td>'
        f'<td class="num">{fmt_int(tot["create_cnt"])}</td>'
        f'<td class="num">{fmt_int(tot["success_cnt"])}</td>'
        f'<td class="num">{fmt_usd(tot["success_amount_usd"])}</td>'
        f'<td class="num">{fmt_rate(tot["success_rate"])}</td></tr>'
    )
    at = acct["total"]
    at_row = (
        f'<tr class="total"><td colspan="4">TOTAL</td>'
        f'<td class="num">{fmt_int(at["create_cnt"])}</td>'
        f'<td class="num">{fmt_int(at["success_cnt"])}</td>'
        f'<td class="num">{fmt_usd(at["success_amount_usd"])}</td>'
        f'<td class="num">{fmt_rate(at["success_rate"])}</td></tr>'
    )
    bt = biz["total"]
    biz_row = (
        f'<tr class="total"><td colspan="4">TOTAL</td>'
        f'<td class="num">{fmt_int(bt["create_cnt"])}</td>'
        f'<td class="num">{fmt_int(bt["success_cnt"])}</td>'
        f'<td class="num">{fmt_usd(bt["success_amount_usd"])}</td>'
        f'<td class="num">{fmt_rate(bt["success_rate"])}</td></tr>'
    )

    settle_note = (
        f'文件：{esc(Path(settle["file"]).name)} · 环比 {esc(dod_d)} · 同比 {esc(mom_d)}'
        if settle["exists"]
        else "未找到对应文件名日期的网关账号账单汇总（本节为空）"
    )
    settle_rows_html = rows_metric(
        [
            {
                **r,
                "kind": (
                    "pay"
                    if "支付" in str(r.get("side") or "")
                    else ("fund" if "打款" in str(r.get("side") or "") else "")
                ),
            }
            for r in settle.get("rows", [])[:300]
        ],
        ["side", "gateway_account", "mid_account", "bill_day", "settle_count_cmp", "settle_amount_cmp"],
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>网关{esc(title_kind)} {esc(d)}</title>
  <link rel="stylesheet" href="{asset_prefix}styles.css" />
  <script defer src="{asset_prefix}report.js?v=6"></script>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <div class="brand"><a href="{asset_prefix}index.html">← 返回历史列表</a></div>
        <h1>{esc(d)} 网关{esc(title_kind)}</h1>
        <p class="sub">窗口：{esc(payload["window"])} · JISDOR {esc(payload["jisdor_as_of"])} = {payload["jisdor"]:g} · PHP/USD = {payload["php_per_usd"]:g}</p>
        <p class="sub">对比：环比 {esc(dod_d)} · 同比 {esc(mom_d)}（{esc(cmp_note)}）</p>
      </div>
      <div class="pills">
        <div class="pill"><span class="tag id">ID</span> + <span class="tag ph">PH</span></div>
        <div class="pill">成功率 <strong>成功/全部创建</strong></div>
        <div class="pill">波动 <strong>环比+同比</strong></div>
      </div>
    </div>
    <div class="nav" role="tablist">
      <a href="#g1" data-tab="g1" class="active">1 网关维度</a>
      <a href="#g2" data-tab="g2">2 支付网关+方式</a>
      <a href="#g3" data-tab="g3">3 网关账号</a>
      <a href="#g4" data-tab="g4">4 打款错误码</a>
      <a href="#g5" data-tab="g5">5 账号结算金额</a>
      <a href="#g6" data-tab="g6">6 业务维度</a>
    </div>

    <div class="panel tab-panel active" id="g1" data-tab-panel="g1">
      <div class="panel-hd"><h2>1 · 网关维度</h2><div class="meta">创单/成功率含环比·同比</div></div>
      {insight_box(summaries.get("gateway"))}
      {toolbar(kind=True, country=True)}
      <table data-interactive>
        <thead><tr><th>类型</th><th>国家</th><th>网关</th><th class="num">创单</th><th class="num">成功单</th><th class="num">成功金额(USD)</th><th class="num">成功率</th></tr></thead>
        <tbody>
          {tot_row}
          {rows_metric(gw["rows"], ["kind","country","method_name","create_cnt_cmp","success_cnt","success_amount_usd","success_rate_cmp"])}
        </tbody>
      </table>
    </div>

    <div class="panel tab-panel" id="g2" data-tab-panel="g2" hidden>
      <div class="panel-hd"><h2>2 · 支付网关 + 支付方式</h2><div class="meta">仅支付 · 创单/成功率含环比·同比</div></div>
      {insight_box(summaries.get("pay_method_sub"))}
      {toolbar(kind=False, country=True, gateway=True, gateway_opts=sub_gateways)}
      <table data-interactive>
        <thead><tr><th>国家</th><th>网关</th><th>支付方式</th><th class="num">创单</th><th class="num">成功单</th><th class="num">成功金额(USD)</th><th class="num">成功率</th></tr></thead>
        <tbody>
          {rows_metric(sub["rows"], ["country","method_name","sub_name","create_cnt_cmp","success_cnt","success_amount_usd","success_rate_cmp"])}
        </tbody>
      </table>
    </div>

    <div class="panel tab-panel" id="g3" data-tab-panel="g3" hidden>
      <div class="panel-hd"><h2>3 · 网关账号维度</h2><div class="meta">创单/成功率含环比·同比</div></div>
      {insight_box(summaries.get("accounts"))}
      {toolbar(kind=True, country=True)}
      <table data-interactive>
        <thead><tr><th>类型</th><th>国家</th><th>账号</th><th>名称</th><th class="num">创单</th><th class="num">成功单</th><th class="num">成功金额(USD)</th><th class="num">成功率</th></tr></thead>
        <tbody>
          {at_row}
          {rows_metric(acct["rows"], ["kind","country","acct_id","acct_name","create_cnt_cmp","success_cnt","success_amount_usd","success_rate_cmp"])}
        </tbody>
      </table>
    </div>

    <div class="panel tab-panel" id="g4" data-tab-panel="g4" hidden>
      <div class="panel-hd"><h2>4 · 日打款错误码（按网关）</h2><div class="meta">status=90 · 笔数较昨日趋势</div></div>
      {insight_box(summaries.get("fund_errors"))}
      {toolbar(kind=False, country=True)}
      <table data-interactive>
        <thead><tr><th>国家</th><th>网关</th><th>错误 MSG</th><th class="num">笔数</th><th class="num">占该网关失败%</th></tr></thead>
        <tbody>
          {rows_metric(err["rows"], ["country","method_name","error_msg","fail_cnt_cmp","share_pct"])}
        </tbody>
      </table>
    </div>

    <div class="panel tab-panel" id="g5" data-tab-panel="g5" hidden>
      <div class="panel-hd"><h2>5 · 网关账号结算金额</h2><div class="meta">{settle_note}</div></div>
      {insight_box(summaries.get("settlement"))}
      {toolbar(kind=True, country=False)}
      <table data-interactive>
        <thead><tr><th>支付/打款</th><th>网关账号</th><th>中台账号</th><th>最新账单日</th><th class="num">总笔数</th><th class="num">结算金额(USD)</th></tr></thead>
        <tbody>
          {settle_rows_html if settle.get("rows") else '<tr><td colspan="6">无数据</td></tr>'}
        </tbody>
      </table>
    </div>

    <div class="panel tab-panel" id="g6" data-tab-panel="g6" hidden>
      <div class="panel-hd"><h2>6 · 业务维度</h2><div class="meta">支付/打款 · app_channel · 创单/成功率含环比·同比</div></div>
      {insight_box(summaries.get("business"))}
      {toolbar(kind=True, country=True)}
      <table data-interactive>
        <thead><tr><th>类型</th><th>国家</th><th>业务ID</th><th>业务</th><th class="num">创单</th><th class="num">成功单</th><th class="num">成功金额(USD)</th><th class="num">成功率</th></tr></thead>
        <tbody>
          {biz_row}
          {rows_metric(biz["rows"], ["kind","country","biz_id","biz_name","create_cnt_cmp","success_cnt","success_amount_usd","success_rate_cmp"])}
        </tbody>
      </table>
    </div>
    <div class="footer">生成时间本地 · data.json 同目录可机读</div>
  </div>
</body>
</html>
"""


def render_index(days: list[str], weeks: list[str]) -> str:
    day_cards = []
    for d in days:
        day_cards.append(
            f'<a class="day-card" href="days/{d}/index.html">'
            f'<div class="date">{d}</div>'
            f'<div class="desc">日报 · 六类表</div>'
            f'<div class="go">查看当日 →</div></a>'
        )
    week_cards = []
    for w in weeks:
        week_cards.append(
            f'<a class="day-card" href="weeks/{w}/index.html">'
            f'<div class="date">{w.replace("_", " ～ ")}</div>'
            f'<div class="desc">周报 · 同维度 + 周环比/同比</div>'
            f'<div class="go">查看当周 →</div></a>'
        )
    day_body = (
        "\n".join(day_cards)
        if day_cards
        else '<div class="note">暂无日报，先跑 build_gateway_daily_report.py</div>'
    )
    week_body = (
        "\n".join(week_cards)
        if week_cards
        else '<div class="note">暂无周报；可跑 --week 2026-12-07:2026-12-13</div>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>网关日/周报 · 历史列表</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <div class="brand">Gateway Daily / Weekly Report</div>
        <h1>网关日/周报</h1>
        <p class="sub">日报按天；周报按周一～周日，对比=上周环比 + 上月同星期周同比</p>
      </div>
      <div class="pills">
        <div class="pill">范围 <strong>ID + PH</strong></div>
        <div class="pill">六类维度 <strong>同口径</strong></div>
        <div class="pill">金额 <strong>成功额 / 当月1日 JISDOR</strong></div>
      </div>
    </div>
    <div class="panel">
      <div class="panel-hd"><h2>周报</h2><div class="meta">路径：网关日报/weeks/开始_结束/</div></div>
      <div class="day-list">{week_body}</div>
    </div>
    <div class="panel" style="margin-top:18px">
      <div class="panel-hd"><h2>日报</h2><div class="meta">路径：网关日报/days/YYYY-MM-DD/</div></div>
      <div class="day-list">{day_body}</div>
    </div>
  </div>
</body>
</html>
"""


def list_existing_days() -> list[str]:
    days_dir = ROOT / "days"
    if not days_dir.exists():
        return []
    out = []
    for p in days_dir.iterdir():
        if p.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.name) and (p / "index.html").exists():
            out.append(p.name)
    return sorted(out, reverse=True)


def list_existing_weeks() -> list[str]:
    weeks_dir = ROOT / "weeks"
    if not weeks_dir.exists():
        return []
    out = []
    for p in weeks_dir.iterdir():
        if (
            p.is_dir()
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}", p.name)
            and (p / "index.html").exists()
        ):
            out.append(p.name)
    return sorted(out, reverse=True)


def write_index() -> None:
    days = list_existing_days()
    weeks = list_existing_weeks()
    (ROOT / "index.html").write_text(render_index(days, weeks), encoding="utf-8")
    print(f"index {ROOT / 'index.html'} days={len(days)} weeks={len(weeks)}", flush=True)


def main() -> None:
    args = parse_args()
    php_fx = float(args.php_fx)
    week = parse_week_range(args)
    if week and args.date:
        raise SystemExit("--date 与 --week/--week-end 不能同时用")

    if week:
        d_start, d_end = week
        jisdor = fetch_jisdor(d_end, args.jisdor)
        print(
            f"report_week={fmt_range(d_start, d_end)} jisdor={jisdor} php_fx={php_fx}",
            flush=True,
        )
        payload = build_week_payload(d_start, d_end, jisdor, php_fx)
        out_dir = ROOT / "weeks" / f"{d_start.isoformat()}_{d_end.isoformat()}"
    else:
        d0 = report_day(args)
        jisdor = fetch_jisdor(d0, args.jisdor)
        print(f"report_date={d0} jisdor={jisdor} php_fx={php_fx}", flush=True)
        payload = build_payload(d0, jisdor, php_fx)
        out_dir = ROOT / "days" / d0.isoformat()

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "data.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "index.html").write_text(render_day_html(payload), encoding="utf-8")
    write_index()
    print(f"wrote {out_dir / 'index.html'}", flush=True)
    print(
        f"period={payload.get('period')} "
        f"gateway_rows={len(payload['gateway']['rows'])} "
        f"acct_rows={len(payload['accounts']['rows'])} "
        f"biz_rows={len(payload['business']['rows'])} "
        f"errors={len(payload['fund_errors']['rows'])} "
        f"settle={'yes' if payload['settlement']['exists'] else 'no'}",
        flush=True,
    )


if __name__ == "__main__":
    main()
