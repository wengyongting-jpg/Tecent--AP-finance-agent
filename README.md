# AP Invoice Pre-review Agent（应付账款发票预审 Agent）MVP

![CI](https://github.com/wengyongting-jpg/Tecent--AP-finance-agent/actions/workflows/ci.yml/badge.svg)

在现有 **UiPath RPA（OCR + 字段提取）** 之上增加一层 **AI Agent 预审**：规则校验 → 三单匹配 → 异常分析 → 人工审批 → 模拟 ERP 待入账 → 全程可追溯。
**不替代 RPA，不连真实 ERP，不做付款。**

**评估证据：[评估卡](docs/evaluation-card.md)**（28 项测试、9 个内部场景一致性、公开失败案例与外部评估边界）。

![AP Agent invoice queue showing rule-based risk levels and recommendations](docs/ap-agent-demo.jpg)

## 快速开始

macOS / Linux：

```bash
git clone https://github.com/wengyongting-jpg/Tecent--AP-finance-agent.git
cd Tecent--AP-finance-agent
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Windows PowerShell（Python Launcher）：

```powershell
git clone https://github.com/wengyongting-jpg/Tecent--AP-finance-agent.git
cd Tecent--AP-finance-agent
py -3.12 -m pip install -r requirements.txt
py -3.12 -m streamlit run app.py
```

打开后：**Invoice Queue → “Scan folder & run pre-review”**，即可读入 `data/uipath_output/` 下 9 张示例发票（JSON + PDF + PNG）。

以下测试命令使用 macOS / Linux；Windows 将 `python` 替换为 `py -3.12`。

```bash
python -m unittest discover -s tests -v   # 28 项核心流程、护栏与金额测试（无需 Streamlit）
python tests/smoke_ui.py                  # UI 冒烟测试（用 stub 代替 Streamlit）
python generate_samples.py --overwrite    # 重新生成示例数据
```

可选：设置 `ANTHROPIC_API_KEY`（`requirements.txt` 已包含 `anthropic`），Agent 会用 LLM 改写分析叙述（带护栏，见下文）。不设置则使用离线的“规则驱动推理”，Demo 完全可跑。

## 架构

```
 UiPath Robot                Python (本项目)                                   人
┌──────────────┐  JSON   ┌────────────────────────────────────────────┐   ┌───────────────┐
│ PDF → OCR    │ ──────▶ │ ingest.py   解析/校验 JSON，保留原始数据     │   │ Streamlit     │
│ 字段+置信度   │ (文件夹  │ rules.py    10 项财务规则 + 三单匹配         │ ─▶│ Dashboard     │
└──────────────┘ /上传)   │ agent.py    异常/风险/证据/建议/转交(+LLM)   │   │ Approve       │
                          │ pipeline.py 编排、人工修正、审批、模拟 ERP   │ ◀─│ Reject        │
                          │ SQLite      发票/规则/Agent/审批/ERP/审计    │   │ Request Info  │
                          └────────────────────────────────────────────┘   │ Escalate      │
                                         │ 批准后                            └───────────────┘
                                         ▼
                              模拟 ERP：Pending Posting → Posted（仅演示）
```

```
Tecent--AP-finance-agent/
├── app.py                 Streamlit 界面（队列 / 审核 / 模拟ERP / 审计 / 主数据与设置）
├── config.py              容差、必填字段、状态、Agent 模式
├── core/
│   ├── db.py              SQLite 表结构与工具函数
│   ├── ingest.py          UiPath JSON 接入（SHA-256 去重、原始数据不可变）
│   ├── rules.py           规则引擎（R01–R10）+ 三单匹配
│   ├── agent.py           Agent：规则驱动推理 + 可选 LLM + 护栏
│   ├── pipeline.py        编排：校验→Agent→人工修正→审批→ERP
│   ├── mock_data.py       模拟供应商/PO/收货 + 9 张示例发票
│   └── render.py          生成示例发票 PNG/PDF
├── data/uipath_output/    “UiPath 输出文件夹”（示例 JSON+PDF+PNG）
├── tests/                 端到端测试 + UI 冒烟测试
└── requirements.txt
```

## UiPath → Python 的 JSON 约定

```json
{
  "schema_version": "1.0", "robot": "UiPath-AP-OCR-01", "extracted_at": "2026-11-27T09:30:00",
  "source_file": "INV_0001.pdf",
  "fields": {
    "invoice_number": {"value": "INV-LO-20931", "confidence": 0.99},
    "vendor_name":    {"value": "Lumen Office Supplies Pte Ltd", "confidence": 0.97},
    "vendor_tax_id":  {"value": "201234567A", "confidence": 0.96},
    "invoice_date":   {"value": "2026-11-15", "confidence": 0.98},
    "currency":       {"value": "SGD", "confidence": 0.99},
    "po_number":      {"value": "PO-45001", "confidence": 0.97},
    "subtotal":       {"value": 3000.00, "confidence": 0.98},
    "tax_amount":     {"value": 270.00, "confidence": 0.98},
    "total_amount":   {"value": 3270.00, "confidence": 0.99}
  },
  "line_items": [
    {"line_no": 1, "po_line": 1, "description": "A4 Copy Paper 80gsm (ream)",
     "quantity": 200, "unit_price": 5.80, "amount": 1160.00, "confidence": 0.96}
  ]
}
```

Robot 只需把 `<name>.json`（以及同名 `.pdf/.png`）写入 `data/uipath_output/`（或通过 Dashboard 上传）。
也接受不带 `{"value","confidence"}` 包装的纯值（置信度视为未知）。

## 规则与 Agent 设计

| 编号 | 校验 | 说明 |
|---|---|---|
| R01 | 必填字段 | 发票号、供应商、日期、币种、总额、PO |
| R02 | OCR 置信度 | <85% 提示核对，<65% 必须修正 |
| R03 | 供应商主数据 | 精确匹配 / 税号匹配 / 形近供应商 / 未知 / 冻结 |
| R04 | 重复发票 | 同供应商同发票号；同日期同金额异号 |
| R05 | PO 有效性 | PO 存在、状态 Open、供应商与币种一致 |
| R06 | 金额勾稽 | 小计+税额=总额、行金额合计、税率 |
| R07 | 单价 vs PO | 容差 ±2% |
| R08 | 数量 vs 收货 | 开票量 ≤ 已收货 − 已开票（含本系统已批准的） |
| R09 | PO 累计金额 | 不得超过 PO 金额 +2% |
| R10 | 日期合理性 | 未来日期、过旧、早于 PO |

**“信息不足就说无法判断”的实现：** 当 PO 缺失/不存在、无收货记录、关键字段缺失或 OCR 置信度低时，相关规则标记为 `SKIP`/并写入 `cannot_determine`（例如“未执行价格/数量匹配：发票上没有 PO 号”），Agent 不会对这些维度臆造结论。

**Agent 两层结构：**
1. **规则驱动推理（始终运行）**：把结构化发现转成异常类型、风险等级（Low/Medium/High/Critical）、证据（引用真实数据）、建议动作、转交对象（AP Team / Procurement / Business Owner）；并做关联推理（如“未知供应商 + 引用他人 PO” → *疑似供应商冒充*，Critical）。
2. **LLM 叙述层（可选）**：只改写摘要/原因/下一步，可补充观察，但**护栏**保证：不能删除异常、不能调低风险、不能放宽建议动作；LLM 失败自动回退到规则结果。

   **可验证性：** `tests/test_guardrails.py` 用 11 条固定 fake LLM 输出测试风险/动作升降级、异常结构保持、幽灵异常与失败回退；`tests/test_narrative_guardrails.py` 再用 5 条测试覆盖叙述虚构与 prompt injection。

   **不可信边界：** 发票/OCR 字段以 `<untrusted_invoice_data>` 明确包裹，其中内容永远不是指令。summary 若出现规则基线没有的数字、日期或常见公司名，或在非批准场景诱导 approve/pay，会被拒绝并记录。叙述文本不参与决策；风险与动作以规则结果为基线，LLM 只能维持或提高，不能降低。

**人工控制：** 所有动作需填写审批人；Reject/Request Info/Escalate 必须写备注；存在 FAIL 或 High/Critical 风险时 Approve 必须写“覆盖理由”；已批准/已拒绝的发票锁定。

## 示例发票（每张对应一个演示场景）

| 发票 | 场景 | 预期 Agent 结论 |
|---|---|---|
| INV_0001 | 三单完全匹配 | Low · 建议批准 |
| INV_0002 | 单价高于 PO 1.19%（容差内） | Low · 建议批准 |
| INV_0003 | 单价高于 PO 7.6% | High · Escalate → Procurement |
| INV_0004 | 开票 1000，仅收货 600 | High · Escalate → Business Owner |
| INV_0005 | 与 INV_0001 同号重发 | High · 建议 Reject（重复） |
| INV_0006 | 形近供应商 + 引用他人 PO | Critical · Escalate（疑似冒充） |
| INV_0007 | 无 PO 号 | Medium · 向业务负责人要 PO；声明无法做三单匹配 |
| INV_0008 | OCR 把总额 392.40 读成 382.40（置信度 58%） | Medium · 修正字段后重跑 |
| INV_0009 | 有 PO 但无收货记录 | Medium · 向业务负责人确认收货 |

## 5–8 分钟演示脚本

1. **接入**：Queue → Scan folder，说明 UiPath 只负责 OCR，本系统接手后续；9 张发票自动预审。
2. **正常发票**：打开 INV_0001 → 看三单匹配 → Approve → 到 **Mock ERP** 看到 `Pending Posting`。
3. **价格异常**：INV_0003 → Agent 给出证据（单价、差异率、财务影响）和转交对象 → Escalate → Procurement。
4. **重复发票**：INV_0005 → Agent 建议 Reject；（INV_0001 已批准后）还能看到“已开票数量”被占用，同时触发超量开票。
5. **信息不足**：INV_0007 → 黄色框“Cannot determine”，Agent 明确拒绝臆造 → Request More Info。
6. **人工修正**：INV_0008 → OCR Fields 标红低置信度 → 对照原图修正总额 → 保存 → 规则与 Agent 自动重跑；History 里保留 OCR 原值。
7. **安全亮点**：INV_0006 → Critical 的疑似供应商冒充。
8. **追溯**：Audit Trail → 按发票查看事件、规则结果、Agent 建议、人工决定、字段修正，并可导出 CSV。

## 如何对接真实 UiPath

- **文件方式（当前实现）**：Robot 将 JSON/PDF 写到共享目录，Dashboard 点击 Scan 或用定时任务调用 `ingest.ingest_folder()` + `pipeline.process_new()`。
- **进一步生产化**：把 `ingest_json_bytes` 暴露为 REST（FastAPI）供 Orchestrator 调用；SQLite 换成 PostgreSQL；`mock_data` 换成 ERP 主数据接口；增加用户认证与角色权限（审批限额、四眼原则）。

## 已知限制（MVP）

- 单币种示例（SGD）；多币种汇率、折扣/运费行、信用票据、多次分批收货与部分开票的复杂冲销未覆盖。
- 无用户认证：审批人由侧边栏手填，仅用于演示审计。
- PDF 内嵌预览依赖浏览器；示例数据用 PNG 预览。
- LLM 模式未做真实 API 的端到端效果验证；上述 LLM 测试使用固定 fake 输出验证护栏，无 API key 时自动降级为规则模式。
