"""CrossFlow-Agent: Deterministic SQL + Rule Engine + AI Workflow for Cross-Border ERP Reconciliation."""

from __future__ import annotations

import csv
import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

FX_TO_USD: Dict[str, float] = {
    "USD": 1.0,
    "EUR": 1.08,
    "GBP": 1.27,
    "CAD": 0.72,
    "JPY": 0.0066,
}

DEFAULT_MIN_MARGIN_RATE = 0.08
DEFAULT_SHIPPING_OVERAGE_RATIO = 0.35
DEFAULT_FX_VARIANCE_RATIO = 0.03


@dataclass
class AuditFinding:
    rule_id: str
    severity: str  # CRITICAL | HIGH | MEDIUM
    order_id: str
    channel: str
    sku: str
    title: str
    detail: str
    estimated_loss_usd: float
    recommended_action: str


class CrossFlowEngine:
    """SQLite-backed cross-border ERP order, SKU cost, and logistics reconciliation engine."""

    def __init__(
        self,
        min_margin_rate: float = DEFAULT_MIN_MARGIN_RATE,
        shipping_overage_ratio: float = DEFAULT_SHIPPING_OVERAGE_RATIO,
        fx_variance_ratio: float = DEFAULT_FX_VARIANCE_RATIO,
    ) -> None:
        self.min_margin_rate = min_margin_rate
        self.shipping_overage_ratio = shipping_overage_ratio
        self.fx_variance_ratio = fx_variance_ratio

    @staticmethod
    def _to_float(val: Any, default: float = 0.0) -> float:
        try:
            if val is None or str(val).strip() == "":
                return default
            return float(str(val).replace(",", "").strip())
        except ValueError:
            return default

    @staticmethod
    def _to_int(val: Any, default: int = 0) -> int:
        try:
            if val is None or str(val).strip() == "":
                return default
            return int(float(str(val).replace(",", "").strip()))
        except ValueError:
            return default

    def _build_db(
        self,
        orders: List[Dict[str, Any]],
        skus: List[Dict[str, Any]],
        logistics: List[Dict[str, Any]],
    ) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.executescript(
            """
            CREATE TABLE orders (
                row_num INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                sku TEXT NOT NULL,
                qty INTEGER NOT NULL,
                currency TEXT NOT NULL,
                gross_amount REAL NOT NULL,
                platform_fee REAL NOT NULL,
                settled_usd REAL NOT NULL,
                status TEXT NOT NULL,
                warehouse TEXT NOT NULL,
                order_date TEXT NOT NULL
            );
            CREATE TABLE sku_catalog (
                sku TEXT PRIMARY KEY,
                product_name TEXT NOT NULL,
                unit_cost_usd REAL NOT NULL,
                std_ship_usd REAL NOT NULL,
                available_stock INTEGER NOT NULL,
                daily_velocity REAL NOT NULL
            );
            CREATE TABLE logistics_bills (
                bill_id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                carrier TEXT NOT NULL,
                actual_ship_usd REAL NOT NULL,
                dispatch_status TEXT NOT NULL
            );
            """
        )
        cur.executemany(
            """
            INSERT INTO orders (
                order_id, channel, sku, qty, currency, gross_amount,
                platform_fee, settled_usd, status, warehouse, order_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    str(o["order_id"]).strip(),
                    str(o["channel"]).strip(),
                    str(o["sku"]).strip(),
                    self._to_int(o["qty"], 1),
                    str(o.get("currency", "USD")).strip().upper(),
                    self._to_float(o["gross_amount"]),
                    self._to_float(o.get("platform_fee", 0)),
                    self._to_float(o.get("settled_usd", 0)),
                    str(o.get("status", "PAID")).strip().upper(),
                    str(o.get("warehouse", "US-WEST")).strip(),
                    str(o.get("order_date", "")).strip(),
                )
                for o in orders
            ],
        )
        cur.executemany(
            """
            INSERT OR REPLACE INTO sku_catalog (
                sku, product_name, unit_cost_usd, std_ship_usd, available_stock, daily_velocity
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    str(s["sku"]).strip(),
                    str(s["product_name"]).strip(),
                    self._to_float(s["unit_cost_usd"]),
                    self._to_float(s["std_ship_usd"]),
                    self._to_int(s["available_stock"]),
                    self._to_float(s.get("daily_velocity", 0.0)),
                )
                for s in skus
            ],
        )
        cur.executemany(
            """
            INSERT INTO logistics_bills (
                order_id, carrier, actual_ship_usd, dispatch_status
            ) VALUES (?, ?, ?, ?)
            """,
            [
                (
                    str(b["order_id"]).strip(),
                    str(b["carrier"]).strip(),
                    self._to_float(b["actual_ship_usd"]),
                    str(b.get("dispatch_status", "DISPATCHED")).strip().upper(),
                )
                for b in logistics
            ],
        )
        conn.commit()
        return conn

    def reconcile(
        self,
        orders: List[Dict[str, Any]],
        skus: List[Dict[str, Any]],
        logistics: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        conn = self._build_db(orders, skus, logistics)
        cur = conn.cursor()
        findings: List[AuditFinding] = []

        # R5a: Duplicate order IDs imported into ERP (ANSI / MySQL ONLY_FULL_GROUP_BY safe)
        dup_rows = cur.execute(
            """
            SELECT order_id, MIN(channel) AS channel, MIN(sku) AS sku,
                   COUNT(*) AS cnt, SUM(settled_usd) AS total_usd
            FROM orders
            GROUP BY order_id
            HAVING COUNT(*) > 1
            """
        ).fetchall()
        dup_order_ids = {r["order_id"] for r in dup_rows}
        for r in dup_rows:
            extra_copies = r["cnt"] - 1
            est_loss = round((r["total_usd"] / r["cnt"]) * extra_copies, 2)
            findings.append(
                AuditFinding(
                    rule_id="R5_DUP_ORDER",
                    severity="CRITICAL",
                    order_id=r["order_id"],
                    channel=r["channel"],
                    sku=r["sku"],
                    title="ERP 重复导单风险",
                    detail=f"订单 {r['order_id']} 在 ERP 中重复导入 {r['cnt']} 次，存在二次扣减库存与重复发货隐患。",
                    estimated_loss_usd=est_loss,
                    recommended_action="冻结重复工单并在 ERP 启用 order_id 唯一索引去重。",
                )
            )

        # R1: Missing SKU mapping in ERP master catalog (ANSI / MySQL ONLY_FULL_GROUP_BY safe)
        missing_sku_rows = cur.execute(
            """
            SELECT o.order_id, MIN(o.channel) AS channel, o.sku, MIN(o.settled_usd) AS settled_usd
            FROM orders o
            LEFT JOIN sku_catalog s ON o.sku = s.sku
            WHERE s.sku IS NULL
            GROUP BY o.order_id, o.sku
            """
        ).fetchall()
        for r in missing_sku_rows:
            findings.append(
                AuditFinding(
                    rule_id="R1_MISSING_SKU",
                    severity="HIGH",
                    order_id=r["order_id"],
                    channel=r["channel"],
                    sku=r["sku"],
                    title="平台 SKU 未映射 ERP 主数据",
                    detail=f"SKU「{r['sku']}」在 ERP 成本主表缺失，无法自动核算毛利及扣减海外仓库存。",
                    estimated_loss_usd=round(r["settled_usd"] * 0.2, 2),
                    recommended_action="在领星/聚水潭补充平台 SKU 与本地 SKU 映射并补录采购成本。",
                )
            )

        # Joined reconciliation for distinct orders with valid SKU (ANSI ROW_NUMBER deduplication)
        joined_rows = cur.execute(
            """
            WITH dedup_orders AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY row_num ASC) AS rn
                FROM orders
            )
            SELECT
                o.order_id, o.channel, o.sku, o.qty, o.currency,
                o.gross_amount, o.platform_fee, o.settled_usd, o.status, o.warehouse,
                s.product_name, s.unit_cost_usd, s.std_ship_usd, s.available_stock, s.daily_velocity,
                l.carrier, l.actual_ship_usd, l.dispatch_status
            FROM dedup_orders o
            LEFT JOIN sku_catalog s ON o.sku = s.sku
            LEFT JOIN logistics_bills l ON o.order_id = l.order_id
            WHERE o.rn = 1
            ORDER BY o.row_num ASC
            """
        ).fetchall()

        total_gmv_usd = 0.0
        for r in joined_rows:
            fx = FX_TO_USD.get(r["currency"], 1.0)
            expected_net_usd = round((r["gross_amount"] - r["platform_fee"]) * fx, 2)
            total_gmv_usd += round(r["gross_amount"] * fx, 2)

            # R5b: Refunded order still dispatched by warehouse
            if r["status"] == "REFUNDED" and r["dispatch_status"] == "DISPATCHED":
                est_loss = round((r["unit_cost_usd"] or 0.0) * r["qty"] + (r["actual_ship_usd"] or 0.0), 2)
                findings.append(
                    AuditFinding(
                        rule_id="R5_REFUND_SHIPPED",
                        severity="CRITICAL",
                        order_id=r["order_id"],
                        channel=r["channel"],
                        sku=r["sku"],
                        title="已全额退款但海外仓仍出库",
                        detail=f"平台状态已标记 REFUNDED，但承运商 {r['carrier']} 账单显示已发运，直接损失货值与运费。",
                        estimated_loss_usd=est_loss,
                        recommended_action="立即联系海外仓拦截包裹，并将退款 Webhook 设为出库前强制校验。",
                    )
                )
                continue

            # R6: FX / Settlement variance
            if expected_net_usd > 0 and r["status"] != "REFUNDED":
                diff = round(expected_net_usd - r["settled_usd"], 2)
                variance_ratio = abs(diff) / expected_net_usd
                if variance_ratio > self.fx_variance_ratio:
                    findings.append(
                        AuditFinding(
                            rule_id="R6_FX_VARIANCE",
                            severity="MEDIUM",
                            order_id=r["order_id"],
                            channel=r["channel"],
                            sku=r["sku"],
                            title="多币种实收结算金额异常偏差",
                            detail=(
                                f"{r['currency']} 折算净应收 ${expected_net_usd:.2f}，"
                                f"实际入账 ${r['settled_usd']:.2f}（偏差 {variance_ratio*100:.1f}%）。"
                            ),
                            estimated_loss_usd=max(diff, 0.0),
                            recommended_action="核对平台隐性扣款（广告抵扣/仓储费/汇损）并拉取结算明细。",
                        )
                    )

            if r["unit_cost_usd"] is None:
                continue

            actual_ship = r["actual_ship_usd"] if r["actual_ship_usd"] is not None else r["std_ship_usd"] * r["qty"]
            std_ship_total = round(r["std_ship_usd"] * r["qty"], 2)

            # R3: Logistics overcharge
            if r["actual_ship_usd"] is not None and std_ship_total > 0:
                over_ratio = (actual_ship - std_ship_total) / std_ship_total
                if over_ratio > self.shipping_overage_ratio:
                    over_usd = round(actual_ship - std_ship_total, 2)
                    findings.append(
                        AuditFinding(
                            rule_id="R3_SHIPPING_OVERAGE",
                            severity="HIGH",
                            order_id=r["order_id"],
                            channel=r["channel"],
                            sku=r["sku"],
                            title="物流实扣运费异常虚高",
                            detail=(
                                f"标准运费 ${std_ship_total:.2f}，{r['carrier']} 实扣 ${actual_ship:.2f}"
                                f"（超出 {over_ratio*100:.1f}%，疑似抛重误量或偏远附加费）。"
                            ),
                            estimated_loss_usd=over_usd,
                            recommended_action="自动导出运单号提交物流商复称申诉，并核查 ERP 包裹尺寸模板。",
                        )
                    )

            # R2: Negative / Thin Margin
            if r["status"] != "REFUNDED" and r["settled_usd"] > 0:
                cogs = round(r["unit_cost_usd"] * r["qty"], 2)
                profit = round(r["settled_usd"] - cogs - actual_ship, 2)
                margin_rate = profit / r["settled_usd"]
                if profit < 0 or margin_rate < self.min_margin_rate:
                    sev = "CRITICAL" if profit < 0 else "HIGH"
                    title = "单笔订单毛利倒挂（净亏损）" if profit < 0 else "低毛利红线预警（<8%）"
                    findings.append(
                        AuditFinding(
                            rule_id="R2_MARGIN_ALERT",
                            severity=sev,
                            order_id=r["order_id"],
                            channel=r["channel"],
                            sku=r["sku"],
                            title=title,
                            detail=(
                                f"实收 ${r['settled_usd']:.2f} - 货本 ${cogs:.2f} - 运费 ${actual_ship:.2f} "
                                f"= 净利 ${profit:.2f}（毛利率 {margin_rate*100:.1f}%）。"
                            ),
                            estimated_loss_usd=round(abs(profit), 2) if profit < 0 else round(r["settled_usd"] * 0.05, 2),
                            recommended_action="暂停该 SKU 低价促销活动，复核站内 Coupon 叠加与尾程运费分区。",
                        )
                    )

        # R4: Oversell / Low Stock Alert (aggregated by SKU, ANSI / MySQL ONLY_FULL_GROUP_BY safe)
        stock_rows = cur.execute(
            """
            WITH dedup_orders AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY row_num ASC) AS rn
                FROM orders
            )
            SELECT
                s.sku, s.product_name, s.available_stock, s.daily_velocity,
                SUM(CASE WHEN o.status != 'REFUNDED' THEN o.qty ELSE 0 END) AS demanded_qty,
                MIN(o.channel) AS sample_channel,
                MIN(o.order_id) AS sample_order_id
            FROM sku_catalog s
            JOIN dedup_orders o ON s.sku = o.sku AND o.rn = 1
            GROUP BY s.sku, s.product_name, s.available_stock, s.daily_velocity
            """
        ).fetchall()
        for r in stock_rows:
            days_cover = (r["available_stock"] / r["daily_velocity"]) if r["daily_velocity"] > 0 else 999.0
            if r["demanded_qty"] > r["available_stock"]:
                shortage = r["demanded_qty"] - r["available_stock"]
                findings.append(
                    AuditFinding(
                        rule_id="R4_OVERSELL_RISK",
                        severity="CRITICAL",
                        order_id=r["sample_order_id"],
                        channel=r["sample_channel"],
                        sku=r["sku"],
                        title="海外仓超卖断货风险",
                        detail=f"SKU「{r['sku']}」待履约 {r['demanded_qty']} 件，可用库存仅 {r['available_stock']} 件（缺口 {shortage} 件）。",
                        estimated_loss_usd=round(shortage * 18.0, 2),
                        recommended_action="立即触发多平台自动降权/限购并通知供应链从国内仓空运补货。",
                    )
                )
            elif days_cover < 7.0:
                findings.append(
                    AuditFinding(
                        rule_id="R4_LOW_STOCK",
                        severity="MEDIUM",
                        order_id=r["sample_order_id"],
                        channel=r["sample_channel"],
                        sku=r["sku"],
                        title="可售库存低于 7 天安全线",
                        detail=f"SKU「{r['sku']}」剩余库存 {r['available_stock']} 件，按日销 {r['daily_velocity']:.1f} 件仅够卖 {days_cover:.1f} 天。",
                        estimated_loss_usd=round(r["daily_velocity"] * 12.0, 2),
                        recommended_action="推送飞书采购提醒单，自动生成 30 天备货建议量。",
                    )
                )

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        conn.close()

        severity_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
        findings.sort(key=lambda f: (severity_order.get(f.severity, 9), -f.estimated_loss_usd))
        total_protected_usd = round(sum(f.estimated_loss_usd for f in findings), 2)

        return {
            "summary": {
                "total_rows": len(orders),
                "unique_orders": len(joined_rows),
                "duplicate_orders": len(dup_order_ids),
                "total_gmv_usd": round(total_gmv_usd, 2),
                "findings_count": len(findings),
                "critical_count": sum(1 for f in findings if f.severity == "CRITICAL"),
                "high_count": sum(1 for f in findings if f.severity == "HIGH"),
                "medium_count": sum(1 for f in findings if f.severity == "MEDIUM"),
                "protected_loss_usd": total_protected_usd,
                "latency_ms": elapsed_ms,
            },
            "findings": [asdict(f) for f in findings],
            "feishu_card_payload": self.build_feishu_card(findings, total_protected_usd, len(joined_rows), elapsed_ms),
        }

    @staticmethod
    def build_feishu_card(
        findings: List[AuditFinding],
        total_protected_usd: float,
        unique_orders: int,
        latency_ms: float,
    ) -> Dict[str, Any]:
        top_lines = "\n".join(
            f"- **[{f.severity}] {f.order_id} ({f.sku})**：{f.title} — 预计止损 ${f.estimated_loss_usd:.2f}"
            for f in findings[:5]
        )
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "template": "red" if any(f.severity == "CRITICAL" for f in findings) else "blue",
                    "title": {"tag": "plain_text", "content": f"CrossFlow 跨境 ERP 对账告警（检出 {len(findings)} 项异常）"},
                },
                "elements": [
                    {
                        "tag": "markdown",
                        "content": (
                            f"本次核验 **{unique_orders}** 笔多平台订单（耗时 `{latency_ms}ms`），"
                            f"预计拦截损失 **${total_protected_usd:,.2f} USD**。\n\n{top_lines or '全部订单通过核验，无异常。'}"
                        ),
                    }
                ],
            },
        }


def load_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def run_from_dir(data_dir: Path) -> Dict[str, Any]:
    engine = CrossFlowEngine()
    return engine.reconcile(
        load_csv(data_dir / "sample_erp_orders.csv"),
        load_csv(data_dir / "sample_sku_catalog.csv"),
        load_csv(data_dir / "sample_logistics_bills.csv"),
    )


if __name__ == "__main__":
    base = Path(__file__).resolve().parent.parent / "benchmarks"
    report = run_from_dir(base)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
