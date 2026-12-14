# -*- coding: utf-8 -*-
"""
Created on Tue Dec 30 09:45:23 2025

@author: liguo
"""
import os
#from dotenv import load_dotenv
from typing import TypedDict, Annotated, Sequence, Literal, NotRequired
import operator
from langgraph.graph import StateGraph, END  # 移除 CompiledGraph 导入
from langchain_core.messages import HumanMessage, AIMessage
from langchain_core.prompts import ChatPromptTemplate

from llm_client import chat as llm_chat

# 加载环境变量
#load_dotenv()

# 全局初始化主管实例（避免重复创建）
supervisor = None

# 1. 定义状态结构
class SupervisorState(TypedDict):
    messages: Annotated[Sequence[HumanMessage | AIMessage], operator.add]
    user_query: str
    task_type: NotRequired[Literal["finance", "tech", "health", "unknown"]]
    agent_response: NotRequired[str]
    final_response: NotRequired[str]

# 2. 定义专业智能体
class FinanceAgent:
    """财务智能体"""
    def __call__(self, query: str) -> str:
        return f"财务分析结果：{query} - 建议咨询专业财务顾问，合理规划收支"

class TechAgent:
    """技术智能体"""
    def __call__(self, query: str) -> str:
        return f"技术分析结果：{query} - 建议使用最新技术栈，确保系统稳定性和安全性"

class HealthAgent:
    """健康智能体"""
    def __call__(self, query: str) -> str:
        return f"健康分析结果：{query} - 建议保持规律作息，均衡饮食，适度运动"

# 3. LLM 转接器：让 prompt | llm 的链可用，内部走 llm_client（STRATA / qwen4-35b-a3b）
class StrataLLM:
    temperature: float = 0.1

    def __call__(self, prompt_value) -> str:
        text = prompt_value.to_string() if hasattr(prompt_value, "to_string") else str(prompt_value)
        return llm_chat(text, temperature=self.temperature).strip()


# 4. 创建智能体主管
class AgentSupervisor:
    def __init__(self):
        # 初始化 LLM（STRATA 端点，经 llm_client）
        self.llm = StrataLLM()
        # 任务分类提示词
        self.classify_prompt = ChatPromptTemplate.from_messages([
            ("system", """你是智能体主管，需要根据用户查询判断任务类型。
            任务类型只能是：finance（财务）、tech（技术）、health（健康）、unknown（未知）
            只返回任务类型名称，不要返回其他内容。"""),
            ("user", "{query}")
        ])
        # 结果汇总提示词
        self.summary_prompt = ChatPromptTemplate.from_messages([
            ("system", "你是智能体主管，需要将专业智能体的回复整理成友好的最终回复"),
            ("user", "用户问题：{query}\n智能体回复：{agent_response}"),
        ])
        # 注册智能体
        self.agents = {
            "finance": FinanceAgent(),
            "tech": TechAgent(),
            "health": HealthAgent()
        }

    def classify_task(self, query: str) -> str:
        """分类用户任务"""
        chain = self.classify_prompt | self.llm
        result = chain.invoke({"query": query}).strip().lower()
        return result if result in self.agents else "unknown"

    def dispatch_task(self, task_type: str, query: str) -> str:
        """分发任务给对应智能体"""
        if task_type == "unknown":
            return "无法识别的任务类型，请提供更具体的问题"
        return self.agents[task_type](query)

    def summarize_result(self, query: str, task_type: str, agent_response: str) -> str:
        """汇总结果并生成最终回复"""
        chain = self.summary_prompt | self.llm
        return chain.invoke({
            "query": query,
            "agent_response": agent_response
        })

# 初始化全局主管
def init_supervisor():
    global supervisor
    if supervisor is None:
        supervisor = AgentSupervisor()
    return supervisor

# 4. 定义LangGraph节点
def task_classifier_node(state: SupervisorState) -> dict:
    """任务分类节点（主管第一步）"""
    sup = init_supervisor()
    task_type = sup.classify_task(state["user_query"])
    return {
        "task_type": task_type,
        "messages": list(state["messages"]) + [AIMessage(content=f"任务分类结果：{task_type}")]
    }

def task_dispatcher_node(state: SupervisorState) -> dict:
    """任务分发节点（主管第二步）"""
    sup = init_supervisor()
    agent_response = sup.dispatch_task(state.get("task_type", "unknown"), state["user_query"])
    return {
        "agent_response": agent_response,
        "messages": list(state["messages"]) + [AIMessage(content=f"智能体回复：{agent_response}")]
    }

def result_summarizer_node(state: SupervisorState) -> dict:
    """结果汇总节点（主管第三步）"""
    sup = init_supervisor()
    final_response = sup.summarize_result(
        state["user_query"],
        state.get("task_type", "unknown"),
        state.get("agent_response", "")
    )
    return {
        "final_response": final_response,
        "messages": list(state["messages"]) + [AIMessage(content=f"最终回复：{final_response}")]
    }

# 5. 构建主管工作流
def build_supervisor_graph():
    """构建智能体主管图（移除 CompiledGraph 返回类型）"""
    graph_builder = StateGraph(SupervisorState)
    
    # 添加节点
    graph_builder.add_node("classifier", task_classifier_node)
    graph_builder.add_node("dispatcher", task_dispatcher_node)
    graph_builder.add_node("summarizer", result_summarizer_node)
    
    # 设置边（工作流）
    graph_builder.set_entry_point("classifier")
    graph_builder.add_edge("classifier", "dispatcher")
    graph_builder.add_edge("dispatcher", "summarizer")
    graph_builder.add_edge("summarizer", END)
    
    # 编译图并返回（无需指定 CompiledGraph 类型）
    return graph_builder.compile()

# 6. 测试运行
if __name__ == "__main__":
    # 初始化主管
    init_supervisor()
    # 构建工作流
    supervisor_graph = build_supervisor_graph()
    
    # 测试用例1：财务问题
    print("=== 测试1：财务问题 ===")
    result1 = supervisor_graph.invoke({
        "user_query": "我该如何规划我的年终奖投资？",
        "messages": []
    })
    print(f"最终回复：{result1['final_response']}\n")
    
    # 测试用例2：技术问题
    print("=== 测试2：技术问题 ===")
    result2 = supervisor_graph.invoke({
        "user_query": "Python项目如何进行性能优化？",
        "messages": []
    })
    print(f"最终回复：{result2['final_response']}\n")
    
    # 测试用例3：健康问题
    print("=== 测试3：健康问题 ===")
    result3 = supervisor_graph.invoke({
        "user_query": "长期熬夜对身体有什么危害？",
        "messages": []
    })
    print(f"最终回复：{result3['final_response']}")