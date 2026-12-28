"""私域客户池与持续孵化 Agent 的业务领域。"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Dict, Tuple

from app.agent import AgentError

AGENT_NAME = "private-pool-agent"
BUSINESS_TASK = "统一私域客户池，完成线索分级、孵化阶段推进、触达计划与转化漏斗追踪"
TARGET_USER = "私域运营负责人、客户成功经理、销售运营"
DECISION_KEYS = ("grading", "nurture_actions", "summary")
REVIEW_KEYS = ("approved", "adjustments", "review_note")

STAGES = ["新入池", "已互动", "需求明确", "方案沟通", "POC/报价", "成交/沉淀"]
SAMPLE_TASK = {
    "pool_name": "企业服务私域客户池",
    "period": "2026-12",
    "leads": [
        {"id": "L001", "name": "示例客户A", "stage": "已互动", "interactions": 3, "intent_score": 72, "last_touch_days": 4},
        {"id": "L002", "name": "示例客户B", "stage": "需求明确", "interactions": 6, "intent_score": 88, "last_touch_days": 2},
        {"id": "L003", "name": "示例客户C", "stage": "新入池", "interactions": 0, "intent_score": 35, "last_touch_days": 12},
    ],
    "touch_policy": {"max_days_silent": 7, "weekly_capacity": 10},
}
VARIATION = {"touch_policy": {"max_days_silent": 3, "weekly_capacity": 4},
             "leads": [
                 {"id": "L001", "name": "示例客户A", "stage": "已互动", "interactions": 3, "intent_score": 72, "last_touch_days": 9},
                 {"id": "L002", "name": "示例客户B", "stage": "需求明确", "interactions": 6, "intent_score": 88, "last_touch_days": 2},
             ]}

SYSTEM_DECISION = """你是私域客户池与孵化运营专家。必须只输出 JSON 对象，字段：
- grading: 非空数组，每项含 lead_id(须来自给定线索)、tier(S/A/B/C)、stage(须属于给定阶段)、reason
- nurture_actions: 非空数组，每项含 lead_id、action、channel、timing、expected_signal
- summary: 一句话孵化判断
不得虚构给定线索之外的客户 id；动作必须可执行且有可观察信号。"""

SYSTEM_REVIEW = """你是私域转化复核专家。必须只输出 JSON 对象，字段：
- approved: 布尔值
- adjustments: 数组，每项含 lead_id、field、new_value、reason；无调整时填 [{"lead_id":"无","field":"无","new_value":"无","reason":"分级与触达一致"}]
- review_note: 一句话复核结论
重点核对：沉默超阈值线索是否安排触达、高意向线索是否进入正确孵化阶段、周产能是否超限。"""


def validate_task(task: Dict[str, Any]):
    if not isinstance(task, dict):
        raise AgentError("BAD_TASK", "任务必须是 JSON 对象", "参照 examples/task.json")
    if not isinstance(task.get("leads"), list) or not task["leads"]:
        raise AgentError("NO_LEADS", "leads 须为非空数组", "至少提供 1 条线索")
    for l in task["leads"]:
        if not isinstance(l, dict) or not l.get("id"):
            raise AgentError("BAD_LEAD", "线索缺 id", "补齐线索 id")
    pol = task.get("touch_policy") or {}
    if not isinstance(pol.get("max_days_silent"), (int, float)):
        raise AgentError("BAD_POLICY", "touch_policy 缺 max_days_silent", "填写沉默天数阈值")


def decision_prompt(task: Dict[str, Any]) -> Tuple[str, str]:
    return SYSTEM_DECISION, ("私域池输入：\n" + json.dumps(task, ensure_ascii=False, indent=2)
                             + "\n\n孵化阶段：" + json.dumps(STAGES, ensure_ascii=False))


def execute_plan(task: Dict[str, Any], decision: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 1：消费模型分级与触达决策，计算沉默标记与阶段推进。"""
    grading = decision["grading"]
    actions = decision["nurture_actions"]
    if not isinstance(grading, list) or not grading or not isinstance(actions, list) or not actions:
        raise AgentError("BAD_DECISION", "grading 与 nurture_actions 须为非空数组", "重新生成孵化决策")
    g_by = {g.get("lead_id"): g for g in grading if isinstance(g, dict)}
    a_by = {a.get("lead_id"): a for a in actions if isinstance(a, dict)}
    threshold = float(task["touch_policy"]["max_days_silent"])
    rows = []
    for lead in task["leads"]:
        g = g_by.get(lead["id"], {})
        a = a_by.get(lead["id"], {})
        stage = g.get("stage") if g.get("stage") in STAGES else lead.get("stage", "新入池")
        silent = int(lead.get("last_touch_days") or 0) > threshold
        rows.append({
            "lead_id": lead["id"], "name": lead.get("name", ""),
            "tier": g.get("tier", "C"), "stage": stage,
            "grade_reason": g.get("reason", ""), "silent_alert": silent,
            "last_touch_days": int(lead.get("last_touch_days") or 0),
            "action": a.get("action", "按常规节奏跟进"),
            "channel": a.get("channel", "企微"),
            "timing": a.get("timing", "本周内"),
            "expected_signal": a.get("expected_signal", "有效回复"),
        })
    return {"leads": rows, "summary": decision.get("summary", ""), "pool_name": task.get("pool_name", ""),
            "period": task.get("period", ""), "threshold": threshold}


def review_prompt(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any]) -> Tuple[str, str]:
    return SYSTEM_REVIEW, ("输入：" + json.dumps(task, ensure_ascii=False)
                           + "\n\n决策：" + json.dumps(decision, ensure_ascii=False)
                           + "\n\n孵化对象：" + json.dumps(artifact, ensure_ascii=False))


def apply_review(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any],
                 review: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 2：消费复核决定，生成孵化清单与漏斗统计。"""
    rows = deepcopy(artifact["leads"])
    applied = []
    for adj in (review.get("adjustments") or []):
        if not isinstance(adj, dict) or adj.get("lead_id") == "无":
            continue
        for r in rows:
            if r["lead_id"] == adj.get("lead_id") and adj.get("field") in r:
                r[adj["field"]] = adj.get("new_value")
                applied.append({"lead_id": r["lead_id"], "field": adj["field"], "reason": adj.get("reason", "")})
    cap = int((task.get("touch_policy") or {}).get("weekly_capacity") or 10)
    funnel = {s: sum(1 for r in rows if r["stage"] == s) for s in STAGES}
    deliv = {
        "nurture_plan": rows,
        "funnel": funnel,
        "silent_alerts": [r["lead_id"] for r in rows if r["silent_alert"]],
        "capacity_check": {"weekly_capacity": cap, "planned_touches": len(rows), "within_capacity": len(rows) <= cap},
        "review_note": review.get("review_note", ""),
        "approved": bool(review.get("approved")),
    }
    metrics = {
        "lead_count": len(rows),
        "tier_a_count": sum(1 for r in rows if r["tier"] == "A"),
        "silent_alert_count": len(deliv["silent_alerts"]),
        "stage_count": sum(1 for v in funnel.values() if v > 0),
        "planned_touch_count": len(rows),
        "capacity_ok": int(deliv["capacity_check"]["within_capacity"]),
        "review_adjustments": len(applied),
    }
    return {"deliverables": deliv, "metrics": metrics, "review_note": review.get("review_note", "")}


def render_report(result: Dict[str, Any]) -> str:
    d, m = result["deliverables"], result["metrics"]
    lines = ["# " + result["agent"] + " · 私域孵化运营清单", "",
             "**客户池**：" + str(d.get("pool_name", result["input"].get("pool_name", ""))),
             "**复核结论**：" + ("通过" if d["approved"] else "需人工复核") + " — " + d["review_note"],
             "", "## 线索分级与触达计划", "", "| 线索 | 分层 | 阶段 | 沉默预警 | 动作 | 渠道 | 时机 | 预期信号 |", "|---|---|---|---|---|---|---|---|"]
    for r in d["nurture_plan"]:
        lines.append("| " + " | ".join([str(r.get(k, "")) for k in
                     ("lead_id", "tier", "stage", "silent_alert", "action", "channel", "timing", "expected_signal")]) + " |")
    lines += ["", "## 转化漏斗", "", "| 阶段 | 数量 |", "|---|---|"]
    for s, n in d["funnel"].items():
        lines.append(f"| {s} | {n} |")
    lines += ["", "## 量化验收指标", "", "```json", json.dumps(m, ensure_ascii=False, indent=2), "```"]
    return "\n".join(lines) + "\n"


def suggested_decision_for_test(task: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "grading": [{"lead_id": l["id"], "tier": "A" if l.get("intent_score", 0) >= 80 else "B",
                     "stage": l["stage"], "reason": "按意向分与互动频次"} for l in task["leads"]],
        "nurture_actions": [{"lead_id": l["id"], "action": "发送案例并约访", "channel": "企微",
                             "timing": "本周", "expected_signal": "预约回复"} for l in task["leads"]],
        "summary": "按意向与沉默度安排孵化",
    }
