# CrossFlow-Agent · 跨境电商 ERP 多平台对账与 AI 异常告警工作流

面向跨境电商大卖与多仓贸易团队的 **确定性 SQL 对账引擎 + Dify / n8n 自动化工作流套件**。  
解决「靠人工核对 Amazon / TikTok Shop / Shopify 导出表漏看毛利倒挂、运费虚高、退款仍出库、重复导单与超卖」的高频痛点。

## 核心能力（6 大确定性 SQL 规则，零 AI 幻觉）

| 规则编号 | 风控类型 | 触发条件 | 自动处置动作 |
|---|---|---|---|
| `R1` | SKU 成本映射缺失 | 平台 SKU 未在 ERP 成本主表建档 | 推送 SKU 映射补录工单 |
| `R2` | 毛利倒挂 / 红线预警 | 净利润 `< 0` 或毛利率 `< 8%` | 告警运营暂停叠加促销 |
| `R3` | 尾程运费异常虚高 | 承运商实扣运费超出标准模板 `> 35%` | 自动汇总运单号生成英文复称申诉 |
| `R4` | 海外仓超卖与断货预警 | 待履约量 `> 可售库存` 或可售天数 `< 7 天` | 推送采购补货单并限购 |
| `R5` | 重复导单 / 退款仍发货 | 订单号重复入库，或已退款仍出库 | 拦截重复单并告警海外仓追回包裹 |
| `R6` | 多币种结算汇差异常 | USD/EUR/GBP 折算净额与实收偏差 `> 3%` | 标记隐性广告/仓储扣款核查 |

## 快速验证

```bash
python3 src/reconcile_engine.py
pytest -v
```

## 工作流集成模板
- Dify 工作流 DSL：[workflows/dify-crossflow-agent.yml](workflows/dify-crossflow-agent.yml)
- n8n 定时巡检 + 飞书多维表格告警：[workflows/n8n-erp-reconcile.json](workflows/n8n-erp-reconcile.json)
- 免安装浏览器交互看板：[docs/index.html](docs/index.html)
