# -*- coding: utf-8 -*-

import os
import sys
import uuid
import gradio as gr
from dotenv import load_dotenv
from typing import Dict, TypedDict, Optional

from langgraph.graph import StateGraph, END
from langchain_core.tracers.context import tracing_v2_enabled
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, interrupt
from langgraph.checkpoint.memory import MemorySaver
from llm_client import chat

# ====================== 1. 环境配置（含LangSmith） ======================
load_dotenv()

# 配置LangSmith追踪（有設定 LANGSMITH_API_KEY 時才啟用，避免 401 噪音）
TRACING_ENABLED = bool(os.getenv("LANGSMITH_API_KEY"))
if TRACING_ENABLED:
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ["LANGCHAIN_PROJECT"] = "客户支持聊天机器人-无递归版"
    os.environ["LANGCHAIN_ENDPOINT"] = "https://api.smith.langchain.com"

# ====================== 2. 模型调用函数 ======================
def call_qwen_model(prompt: str, temperature: float = 0.3) -> str:
    """调用模型（经由 llm_client 的 STRATA / qwen4-35b-a3b，带LangSmith追踪）"""
    try:
        return chat(prompt, temperature=temperature).strip()
    except Exception as e:
        return f"模型调用出错：{str(e)}"

# ====================== 3. 状态定义（LangGraph核心） ======================
class SupportState(TypedDict):
    """定义图的状态结构"""
    user_input: str
    chat_history: list
    intent: Optional[str]
    response: Optional[str]

# ====================== 4. 节点定义（核心：每个节点只做单一任务） ======================
def identify_intent_node(state: SupportState) -> SupportState:
    """节点1：识别用户意图"""
    prompt = """
    你是一个客户支持意图识别助手，请分析用户的问题并归类到以下类别之一：
    - faq: 常见问题（账户、产品使用、价格等）
    - technical: 技术问题（故障、报错、功能异常等）
    - complaint: 投诉（服务不满、产品质量、退款等）
    - other: 无法分类的其他问题
    
    只需要返回类别名称，不要返回其他内容。
    
    用户问题：{user_input}
    """.format(user_input=state["user_input"])
    
    intent = call_qwen_model(prompt).lower()
    valid_intents = ["faq", "technical", "complaint", "other"]
    state["intent"] = intent if intent in valid_intents else "other"
    return state

def answer_faq_node(state: SupportState) -> SupportState:
    """节点2：回答常见问题"""
    prompt = """
    你是一个专业的客户支持助手，请友好、简洁地回答用户的常见问题。
    回答要准确、易懂，避免使用专业术语。
    
    聊天历史：{chat_history}
    用户问题：{user_input}
    
    请给出你的回答：
    """.format(
        chat_history=state["chat_history"],
        user_input=state["user_input"]
    )
    
    state["response"] = call_qwen_model(prompt)
    return state

def handle_technical_node(state: SupportState) -> SupportState:
    """节点3：处理技术问题"""
    prompt = """
    你是一个技术支持专家，请详细解答用户的技术问题。
    步骤要清晰，先给出解决方案概述，再分步骤说明。
    
    聊天历史：{chat_history}
    用户问题：{user_input}
    
    请给出你的回答：
    """.format(
        chat_history=state["chat_history"],
        user_input=state["user_input"]
    )
    
    state["response"] = call_qwen_model(prompt)
    return state

def handle_complaint_node(state: SupportState) -> SupportState:
    """节点4：处理投诉问题"""
    prompt = """
    你是一个客户投诉处理专员，请先表达歉意，然后记录投诉内容，
    并给出具体的解决措施和时间承诺。保持语气诚恳、专业。
    
    聊天历史：{chat_history}
    用户问题：{user_input}
    
    请给出你的回复：
    """.format(
        chat_history=state["chat_history"],
        user_input=state["user_input"]
    )
    
    state["response"] = call_qwen_model(prompt)
    return state

def transfer_to_human_node(state: SupportState) -> SupportState:
    """节点5：转接人工客服"""    

    state["response"] = """
    非常抱歉，我暂时无法解答你的问题。
    正在为你转接人工客服，请稍候...
    
    人工客服工作时间：9:00-18:00
    你也可以通过以下方式联系我们：
    - 客服热线：400-123-4567
    - 邮箱：support@example.com
    """
    return state

def transfer_to_human_node_interrupt(state: SupportState) -> SupportState:
    """节点5（中斷版）：转接人工客服。

    使用 langgraph 的 interrupt() 暂停图、等待人工客服回复：
    - 第一次执行：interrupt(payload) 把交接资讯抛给调用端，图暂停，
      invoke 回传的结果会带 "__interrupt__" 键。
    - 人工回复后，用 graph.invoke(Command(resume=value), config) 恢复，
      此时 interrupt() 会直接回传 resume 的值，不重跑节点前面的逻辑。

    注意：必须用带 checkpointer 的图（相同 thread_id），否则无法恢复。
    """
    # 暂停时带给调用端的交接资讯（人工客服需要看到的内容）
    handoff = {
        "type": "transfer_to_human",
        "user_input": state["user_input"],
        "intent": state.get("intent"),
        "chat_history": state.get("chat_history"),
    }
    human_reply = interrupt(handoff)

    # resume 值可能是 dict（人工客服系統）或纯文字（直接输入），统一处理
    if isinstance(human_reply, dict):
        reply = human_reply.get("content") or human_reply.get("reply") or str(human_reply)
    else:
        reply = str(human_reply)

    state["response"] = f"【人工客服回复】{reply}"
    return state

# ====================== 5. 构建图结构（核心：无循环，单次流程） ======================
def build_support_graph(checkpointer=None, use_interrupt: bool = False):
    """
    构建LangGraph图结构：
    1. 定义节点
    2. 定义条件边（意图路由）
    3. 无循环，流程到END终止
    """
    # 1. 创建状态图
    graph = StateGraph(SupportState)
    
    # 2. 添加所有节点
    graph.add_node("identify_intent", identify_intent_node)
    graph.add_node("answer_faq", answer_faq_node)
    graph.add_node("handle_technical", handle_technical_node)
    graph.add_node("handle_complaint", handle_complaint_node)
    graph.add_node("transfer_to_human", transfer_to_human_node)
    if use_interrupt:
        graph.add_node("transfer_to_human_interrupt", transfer_to_human_node_interrupt)
    
    # 3. 设置入口节点
    graph.set_entry_point("identify_intent")
    
    # 4. 定义条件边（意图路由逻辑）
    transfer_target = "transfer_to_human_interrupt" if use_interrupt else "transfer_to_human"

    def route_by_intent(state: SupportState) -> str:
        """根据意图转向不同节点"""
        intent = state["intent"] or ""
        routing_map = {
            "faq": "answer_faq",
            "technical": "handle_technical",
            "complaint": "handle_complaint",
            "other": transfer_target
        }
        return routing_map.get(intent, transfer_target)
    
    # 添加意图路由的条件边
    graph.add_conditional_edges(
        source="identify_intent",
        path=route_by_intent,
        path_map={
            "answer_faq": "answer_faq",
            "handle_technical": "handle_technical",
            "handle_complaint": "handle_complaint",
            "transfer_to_human": "transfer_to_human",
            **({"transfer_to_human_interrupt": "transfer_to_human_interrupt"} if use_interrupt else {}),
        }
    )
    
    # 5. 所有处理节点都指向END（核心：无循环，避免递归）
    graph.add_edge("answer_faq", END)
    graph.add_edge("handle_technical", END)
    graph.add_edge("handle_complaint", END)
    graph.add_edge("transfer_to_human", END)
    if use_interrupt:
        graph.add_edge("transfer_to_human_interrupt", END)
    
    # 6. 编译图（interrupt 流程必须带 checkpointer）
    return graph.compile(checkpointer=checkpointer)

# 初始化图（全局实例）
support_graph = build_support_graph()

# 中斷版圖：轉人工走 interrupt()，需要 checkpointer 才能暂停/恢复
support_graph_interrupt = build_support_graph(checkpointer=MemorySaver(), use_interrupt=True)

# 目前等待人工客服回复的 thread（Gradio 单一对话使用）
PENDING_THREAD: str | None = None


def _invoke(graph, payload, config):
    """执行图（有 LangSmith key 時才包追踪）"""
    if TRACING_ENABLED:
        with tracing_v2_enabled(project_name="客户支持聊天机器人"):
            return graph.invoke(payload, config=config)
    return graph.invoke(payload, config=config)

# ====================== 6. Gradio聊天接口（带LangSmith追踪） ======================
def chat_interface(message, history):
    """
    Gradio聊天接口（使用 interrupt 版圖）：
    1. 一般訊息：新開 thread 執行圖
    2. 若圖在 transfer_to_human_interrupt 暫停（__interrupt__），
       记住 thread_id，下一则讯息视为「人工客服的回复」，
       用 Command(resume=...) 恢复执行
    """
    global PENDING_THREAD
    try:
        # 有等待中的转人工流程：这则讯息当作人工客服回复，恢复执行
        if PENDING_THREAD is not None:
            thread = PENDING_THREAD
            PENDING_THREAD = None
            config: RunnableConfig = {"configurable": {"thread_id": thread}}
            result = _invoke(support_graph_interrupt, Command(resume={"content": message}), config)
            return result.get("response") or "（已恢复执行）"

        # 一般流程：新 thread
        thread = uuid.uuid4().hex[:8]
        config: RunnableConfig = {"configurable": {"thread_id": thread}}
        initial_state: SupportState = {
            "user_input": message,
            "chat_history": history,
            "intent": None,
            "response": None
        }
        result = _invoke(support_graph_interrupt, initial_state, config)

        # 图被 interrupt 暂停：提示用户，并等待下一则讯息作为人工回复
        if isinstance(result, dict) and "__interrupt__" in result:
            intr = result["__interrupt__"][0]
            payload = getattr(intr, "value", intr)
            PENDING_THREAD = thread
            who = payload.get("user_input") if isinstance(payload, dict) else payload
            return (
                "已为你转接人工客服，请稍候...\n"
                f"（待处理问题：{who}）\n"
                "【演示模式】你送出的下一则讯息将被视为人工客服的回复。"
            )

        return result.get("response")
    except Exception as e:
        return f"处理出错：{str(e)}\n请检查模型服务或重试。"


def demo_interrupt():
    """命令行演示 interrupt / resume 流程（python customer_support_bot.py --demo-interrupt）"""
    print("=== 演示：transfer_to_human interrupt 流程 ===")
    thread = "demo_thread"
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    state: SupportState = {
        "user_input": "算了，直接找真人客服。",
        "chat_history": [],
        "intent": None,
        "response": None,
    }

    # 第一次执行：走到 transfer_to_human_interrupt 会暂停
    result = support_graph_interrupt.invoke(state, config=config)
    if isinstance(result, dict) and "__interrupt__" in result:
        intr = result["__interrupt__"][0]
        print("图已暂停，交接payload：", getattr(intr, "value", intr))
    else:
        print("未暂停（意圖可能不是 other）：", result.get("intent"))
        return

    # 人工客服回复后恢复执行：interrupt() 会回传 resume 的值
    final = support_graph_interrupt.invoke(
        Command(resume={"content": "您好，我是工号8848的人工客服，已看到您的账号问题，马上为您处理。"}),
        config=config,
    )
    print("恢复后最终回复：", final.get("response"))

# ====================== 7. 创建Gradio界面 ======================
iface = gr.ChatInterface(
    fn=chat_interface,
    title="客户支持聊天机器人（LangGraph+LangSmith版）",
    description="""
    基于LangGraph + 通义千问(Qwen)构建的智能客户支持系统
    ✅ 完整LangGraph图结构 | ✅ 节点连接与条件边 | ✅ LangSmith追踪
    """,
    examples=[
        ["如何修改我的账户密码？"],
        ["我的软件安装后无法启动怎么办？"],
        ["我对你们的服务非常不满意！"],
        ["你们的产品价格是多少？"]
    ],
    #retry_btn="重新回答",
    #undo_btn="撤销上一步",
    #clear_btn="清空对话"
)

# ====================== 8. 运行应用 ======================
if __name__ == "__main__":
    if "--demo-interrupt" in sys.argv:
        demo_interrupt()
        sys.exit(0)

    print("=== 客户支持聊天机器人启动中 ===")
    print("✅ LangGraph图结构已构建")
    print("✅ LangSmith追踪已启用")
    print("✅ 访问地址：http://127.0.0.1:7860")
    
    iface.launch(
        server_name="127.0.0.1",
        server_port=7860,
        share=False,
        show_error=True
    )