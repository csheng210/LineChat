# -*- coding: utf-8 -*-
"""转人工 interrupt 图的共享模块：让「暂停程序」与「恢复程序」共用同一份定义。

跨程序恢复的关键：checkpointer 用 SqliteSaver（写入同一个 sqlite 档案），
两个程序各自开启、使用同一个 thread_id，就能共享暂停时的状态。
"""
import json
from typing import NotRequired, Optional, TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from llm_client import chat as llm_chat


class HandoffState(TypedDict):
    user_input: str
    intent: NotRequired[Optional[str]]
    response: NotRequired[Optional[str]]


def transfer_to_human_node_interrupt(state: HandoffState) -> dict:
    """转人工节点：interrupt() 暂停图，等人工客服（另一个程序）resume。"""
    handoff = {
        "type": "transfer_to_human",
        "user_input": state["user_input"],
        "intent": state.get("intent"),
    }
    human_reply = interrupt(handoff)

    if isinstance(human_reply, dict):
        reply = human_reply.get("content") or human_reply.get("reply") or str(human_reply)
    else:
        reply = str(human_reply)

    return {"response": f"【人工客服回复】{reply}"}


def simulated_human_reply(handoff: object | None, override: Optional[str] = None) -> str:
    """模拟人工客服：用 LLM 依交接 payload 生成真人风格的回复。"""
    if override:
        return override
    prompt = f"""你是资深人工客服（工号8848）。机器人转接了用户问题给你，交接资讯如下：
{json.dumps(handoff or {}, ensure_ascii=False, indent=2)}

请以人工客服身分写一则回覆：先回应用户的问题或情绪，再给出处理方式。
语气自然、像真人，80字以内，繁体中文。只输出回覆内容本身。"""
    return llm_chat(prompt).strip()


def build_handoff_graph(checkpointer):
    """构建转人工图（checkpointer 由呼叫端提供，跨程序请用 SqliteSaver）。"""
    builder = StateGraph(HandoffState)
    builder.add_node("transfer_to_human_interrupt", transfer_to_human_node_interrupt)
    builder.add_edge(START, "transfer_to_human_interrupt")
    builder.add_edge("transfer_to_human_interrupt", END)
    return builder.compile(checkpointer=checkpointer)


def pending_interrupt_value(graph, config) -> Optional[object]:
    """从 checkpoint 快照取出目前等待中的 interrupt payload。"""
    snap = graph.get_state(config)
    interrupts = getattr(snap, "interrupts", None)
    if not interrupts:
        for task in getattr(snap, "tasks", None) or ():
            task_interrupts = getattr(task, "interrupts", None)
            if task_interrupts:
                interrupts = task_interrupts
                break
    if interrupts:
        return getattr(interrupts[0], "value", interrupts[0])
    return None
