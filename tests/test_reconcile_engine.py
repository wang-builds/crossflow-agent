"""Automated tests for CrossFlow-Agent cross-border ERP reconciliation engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from reconcile_engine import CrossFlowEngine, load_csv, run_from_dir  # noqa: E402


def test_benchmark_detects_all_six_rule_families() -> None:
    report = run_from_dir(ROOT / "benchmarks")
    summary = report["summary"]
    rule_ids = {f["rule_id"] for f in report["findings"]}

    assert summary["total_rows"] == 16
    assert summary["unique_orders"] == 15
    assert summary["duplicate_orders"] == 1
    assert summary["latency_ms"] < 200.0
    assert summary["protected_loss_usd"] > 100.0

    assert "R1_MISSING_SKU" in rule_ids
    assert "R2_MARGIN_ALERT" in rule_ids
    assert "R3_SHIPPING_OVERAGE" in rule_ids
    assert "R4_OVERSELL_RISK" in rule_ids
    assert "R4_LOW_STOCK" in rule_ids
    assert "R5_DUP_ORDER" in rule_ids
    assert "R5_REFUND_SHIPPED" in rule_ids
    assert "R6_FX_VARIANCE" in rule_ids


def test_exact_order_attribution_on_benchmarks() -> None:
    report = run_from_dir(ROOT / "benchmarks")
    by_rule = {}
    for f in report["findings"]:
        by_rule.setdefault(f["rule_id"], set()).add(f["order_id"])

    assert "TTK-20261202-006" in by_rule["R1_MISSING_SKU"]
    assert "AMZ-20261201-003" in by_rule["R2_MARGIN_ALERT"]
    assert "SHP-20261202-007" in by_rule["R3_SHIPPING_OVERAGE"]
    assert "TTK-20261202-005" in by_rule["R4_OVERSELL_RISK"]
    assert "SHP-20261203-009" in by_rule["R5_DUP_ORDER"]
    assert "AMZ-20261202-008" in by_rule["R5_REFUND_SHIPPED"]
    assert "AMZ-20261201-004" in by_rule["R6_FX_VARIANCE"]


def test_clean_orders_produce_zero_findings() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "CLEAN-001",
            "channel": "Amazon-US",
            "sku": "SKU-OK",
            "qty": 1,
            "currency": "USD",
            "gross_amount": 100.0,
            "platform_fee": 15.0,
            "settled_usd": 85.0,
            "status": "PAID",
            "warehouse": "US-WEST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-OK",
            "product_name": "Standard Item",
            "unit_cost_usd": 20.0,
            "std_ship_usd": 8.0,
            "available_stock": 200,
            "daily_velocity": 5.0,
        }
    ]
    logistics = [
        {
            "order_id": "CLEAN-001",
            "carrier": "UPS",
            "actual_ship_usd": 8.2,
            "dispatch_status": "DISPATCHED",
        }
    ]
    report = engine.reconcile(orders, skus, logistics)
    assert report["summary"]["findings_count"] == 0
    assert report["summary"]["protected_loss_usd"] == 0.0
    assert report["feishu_card_payload"]["card"]["header"]["template"] == "blue"


def test_feishu_card_payload_structure() -> None:
    report = run_from_dir(ROOT / "benchmarks")
    card = report["feishu_card_payload"]
    assert card["msg_type"] == "interactive"
    assert card["card"]["header"]["template"] == "red"
    assert "CrossFlow" in card["card"]["header"]["title"]["content"]
    assert len(card["card"]["elements"]) == 1
    assert "USD" in card["card"]["elements"][0]["content"]


def test_duplicate_orders_not_double_counted_in_gmv() -> None:
    orders = load_csv(ROOT / "benchmarks" / "sample_erp_orders.csv")
    skus = load_csv(ROOT / "benchmarks" / "sample_sku_catalog.csv")
    logistics = load_csv(ROOT / "benchmarks" / "sample_logistics_bills.csv")
    report = CrossFlowEngine().reconcile(orders, skus, logistics)
    assert report["summary"]["unique_orders"] == 15
    assert report["summary"]["total_rows"] == 16
    assert report["summary"]["total_gmv_usd"] > 1400.0


def test_refund_not_dispatched_is_safe() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "REF-SAFE-1",
            "channel": "Shopify-US",
            "sku": "SKU-1",
            "qty": 1,
            "currency": "USD",
            "gross_amount": 50.0,
            "platform_fee": 2.0,
            "settled_usd": 48.0,
            "status": "REFUNDED",
            "warehouse": "US-WEST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-1",
            "product_name": "Item",
            "unit_cost_usd": 12.0,
            "std_ship_usd": 5.0,
            "available_stock": 100,
            "daily_velocity": 2.0,
        }
    ]
    logistics = [
        {
            "order_id": "REF-SAFE-1",
            "carrier": "UPS",
            "actual_ship_usd": 0.0,
            "dispatch_status": "CANCELLED",
        }
    ]
    report = engine.reconcile(orders, skus, logistics)
    assert report["summary"]["findings_count"] == 0


def test_thin_margin_below_eight_percent_triggers_high() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "THIN-01",
            "channel": "Amazon-US",
            "sku": "SKU-THIN",
            "qty": 1,
            "currency": "USD",
            "gross_amount": 50.0,
            "platform_fee": 7.5,
            "settled_usd": 42.5,
            "status": "PAID",
            "warehouse": "US-WEST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-THIN",
            "product_name": "Thin Margin Item",
            "unit_cost_usd": 32.0,
            "std_ship_usd": 8.0,
            "available_stock": 100,
            "daily_velocity": 2.0,
        }
    ]
    logistics = [{"order_id": "THIN-01", "carrier": "UPS", "actual_ship_usd": 8.0, "dispatch_status": "DISPATCHED"}]
    report = engine.reconcile(orders, skus, logistics)
    assert any(f["rule_id"] == "R2_MARGIN_ALERT" and f["severity"] == "HIGH" for f in report["findings"])


def test_negative_margin_triggers_critical() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "NEG-01",
            "channel": "TikTok-US",
            "sku": "SKU-NEG",
            "qty": 1,
            "currency": "USD",
            "gross_amount": 25.0,
            "platform_fee": 4.0,
            "settled_usd": 21.0,
            "status": "PAID",
            "warehouse": "US-EAST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-NEG",
            "product_name": "Loss Item",
            "unit_cost_usd": 18.0,
            "std_ship_usd": 7.0,
            "available_stock": 100,
            "daily_velocity": 2.0,
        }
    ]
    logistics = [{"order_id": "NEG-01", "carrier": "USPS", "actual_ship_usd": 7.0, "dispatch_status": "DISPATCHED"}]
    report = engine.reconcile(orders, skus, logistics)
    assert any(f["rule_id"] == "R2_MARGIN_ALERT" and f["severity"] == "CRITICAL" for f in report["findings"])


def test_eur_fx_settlement_within_tolerance_passes() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "EUR-OK-1",
            "channel": "Amazon-DE",
            "sku": "SKU-EUR",
            "qty": 1,
            "currency": "EUR",
            "gross_amount": 100.0,
            "platform_fee": 15.0,
            "settled_usd": 91.5,
            "status": "PAID",
            "warehouse": "DE-FRA",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-EUR",
            "product_name": "EU Item",
            "unit_cost_usd": 20.0,
            "std_ship_usd": 8.0,
            "available_stock": 100,
            "daily_velocity": 3.0,
        }
    ]
    logistics = [{"order_id": "EUR-OK-1", "carrier": "DHL", "actual_ship_usd": 8.5, "dispatch_status": "DISPATCHED"}]
    report = engine.reconcile(orders, skus, logistics)
    assert report["summary"]["findings_count"] == 0


def test_shipping_overage_boundary() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "SHP-OVER-1",
            "channel": "Shopify-US",
            "sku": "SKU-SHP",
            "qty": 1,
            "currency": "USD",
            "gross_amount": 120.0,
            "platform_fee": 4.0,
            "settled_usd": 116.0,
            "status": "PAID",
            "warehouse": "US-WEST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-SHP",
            "product_name": "Heavy Item",
            "unit_cost_usd": 20.0,
            "std_ship_usd": 10.0,
            "available_stock": 100,
            "daily_velocity": 1.0,
        }
    ]
    logistics = [{"order_id": "SHP-OVER-1", "carrier": "UPS", "actual_ship_usd": 15.0, "dispatch_status": "DISPATCHED"}]
    report = engine.reconcile(orders, skus, logistics)
    assert any(f["rule_id"] == "R3_SHIPPING_OVERAGE" and f["estimated_loss_usd"] == 5.0 for f in report["findings"])


def test_workflow_assets_valid_json_and_yaml_text() -> None:
    n8n = json.loads((ROOT / "workflows" / "n8n-erp-reconcile.json").read_text(encoding="utf-8"))
    assert len(n8n["nodes"]) >= 5
    dify_text = (ROOT / "workflows" / "dify-crossflow-agent.yml").read_text(encoding="utf-8")
    assert "CrossFlow-ERP-Reconcile-Agent" in dify_text and "feishu_webhook_node" in dify_text


def test_low_stock_alert_below_seven_days_cover() -> None:
    engine = CrossFlowEngine()
    orders = [
        {
            "order_id": "LOW-01",
            "channel": "Amazon-US",
            "sku": "SKU-LOW",
            "qty": 2,
            "currency": "USD",
            "gross_amount": 160.0,
            "platform_fee": 24.0,
            "settled_usd": 136.0,
            "status": "PAID",
            "warehouse": "US-WEST",
            "order_date": "2026-12-05",
        }
    ]
    skus = [
        {
            "sku": "SKU-LOW",
            "product_name": "Fast Mover",
            "unit_cost_usd": 15.0,
            "std_ship_usd": 6.0,
            "available_stock": 20,
            "daily_velocity": 5.0,
        }
    ]
    logistics = [{"order_id": "LOW-01", "carrier": "UPS", "actual_ship_usd": 12.0, "dispatch_status": "DISPATCHED"}]
    report = engine.reconcile(orders, skus, logistics)
    assert any(f["rule_id"] == "R4_LOW_STOCK" for f in report["findings"])
