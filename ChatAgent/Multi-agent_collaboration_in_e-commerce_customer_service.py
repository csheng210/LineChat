# -*- coding: utf-8 -*-
"""
Created on Tue Dec 30 11:04:48 2025

@author: liguo
"""
import re  # 新增：用于正则提取数字
#from dotenv import load_dotenv
from typing import TypedDict, Annotated, Sequence, List, NotRequired
import operator
from langgraph.graph import StateGraph, END, START
from langchain_core.messages import HumanMessage, AIMessage

from llm_client import chat as llm_chat

# 加载环境变量
#load_dotenv()

# 1. 定义状态结构
class CollaborationState(TypedDict):
    messages: Annotated[Sequence[HumanMessage | AIMessage], operator.add]
    user_query: str
    order_info: NotRequired[dict]
    product_info: NotRequired[dict]
    refund_info: NotRequired[dict]
    collaboration_results: NotRequired[List[str]]
    final_answer: NotRequired[str]


# LLM 转接器：走 llm_client（STRATA / qwen4-35b-a3b），取代 Tongyi
class StrataLLM:
    def invoke(self, prompt: str) -> str:
        return llm_chat(prompt).strip()

# 2. 定义专业智能体
class OrderAgent:
    """订单查询智能体"""
    def __init__(self):
        self.llm = StrataLLM()
    
    def query_order(self, query: str) -> dict:
        """模拟查询订单信息（修复订单号提取逻辑）"""
        # 模拟数据库查询
        mock_orders = {
            "123456": {"order_id": "123456", "status": "已发货", "product": "智能手机", "price": 2999},
            "789012": {"order_id": "789012", "status": "待发货", "product": "平板电脑", "price": 1999}
        }
        
        # 修复：用正则提取6位数字的订单号（无论是否和文字连在一起）
        order_ids = re.findall(r'\d{6}', query)  # 匹配任意位置的6位连续数字
        if order_ids:
            order_info = mock_orders.get(order_ids[0], {"error": "订单不存在"})
        else:
            order_info = {"error": "未找到订单号"}
        
        return {
            "agent": "order_agent",
            "content": f"订单查询结果：{order_info}",
            "data": order_info
        }

class ProductAgent:
    """产品咨询智能体"""
    def __init__(self):
        self.llm = StrataLLM()
    
    def query_product(self, query: str) -> dict:
        """模拟查询产品信息"""
        # 模拟产品数据库
        mock_products = {
            "智能手机": {"型号": "X100", "质保": "1年", "售后": "全国联保"},
            "平板电脑": {"型号": "Pad Pro", "质保": "2年", "售后": "官方门店保修"}
        }
        
        # 提取产品名称
        product_name = "未知产品"
        for name in mock_products.keys():
            if name in query:
                product_name = name
                break
        
        product_info = mock_products.get(product_name, {"error": "产品信息不存在"})
        return {
            "agent": "product_agent",
            "content": f"产品信息查询结果：{product_info}",
            "data": product_info
        }

class RefundAgent:
    """退款处理智能体"""
    def __init__(self):
        self.llm = StrataLLM()
    
    def process_refund(self, query: str, order_info: dict) -> dict:
        """模拟退款处理"""
        # 优化：增加异常判断，避免key不存在报错
        if "error" in order_info:
            refund_info = {"status": "无法退款", "reason": order_info["error"]}
        elif order_info.get("status") == "已发货":
            refund_info = {"status": "需退货后退款", "time": "7-15个工作日", "condition": "商品完好"}
        elif order_info.get("status") == "待发货":
            refund_info = {"status": "可直接退款", "time": "1-3个工作日", "condition": "无"}
        else:
            refund_info = {"status": "无法退款", "reason": "订单状态异常"}
        
        return {
            "agent": "refund_agent",
            "content": f"退款处理结果：{refund_info}",
            "data": refund_info
        }

class CollaborationSupervisor:
    """协作主管"""
    def __init__(self):
        self.llm = StrataLLM()
        self.order_agent = OrderAgent()
        self.product_agent = ProductAgent()
        self.refund_agent = RefundAgent()
    
    def merge_results(self, state: CollaborationState) -> str:
        """合并多智能体结果"""
        merge_prompt = f"""
        请整合以下信息，给用户一个完整、友好的回复：
        用户问题：{state['user_query']}
        订单信息：{state.get('order_info', {})}
        产品信息：{state.get('product_info', {})}
        退款信息：{state.get('refund_info', {})}
        要求：回复简洁明了，直接回答用户的退款问题，不要多余的客套话。
        """
        return self.llm.invoke(merge_prompt)

# 3. 定义LangGraph节点
def order_agent_node(state: CollaborationState) -> dict:
    """订单智能体节点"""
    agent = OrderAgent()
    result = agent.query_order(state["user_query"])
    return {
        "order_info": result["data"],
        "collaboration_results": list(state.get("collaboration_results") or []) + [result["content"]],
        "messages": list(state["messages"]) + [AIMessage(content=result["content"])]
    }

def product_agent_node(state: CollaborationState) -> dict:
    """产品智能体节点"""
    agent = ProductAgent()
    result = agent.query_product(state["user_query"])
    return {
        "product_info": result["data"],
        "collaboration_results": list(state.get("collaboration_results") or []) + [result["content"]],
        "messages": list(state["messages"]) + [AIMessage(content=result["content"])]
    }

def refund_agent_node(state: CollaborationState) -> dict:
    """退款智能体节点"""
    agent = RefundAgent()
    result = agent.process_refund(state["user_query"], state.get("order_info") or {})
    return {
        "refund_info": result["data"],
        "collaboration_results": list(state.get("collaboration_results") or []) + [result["content"]],
        "messages": list(state["messages"]) + [AIMessage(content=result["content"])]
    }

def merge_results_node(state: CollaborationState) -> dict:
    """结果合并节点"""
    supervisor = CollaborationSupervisor()
    final_answer = supervisor.merge_results(state)
    return {
        "final_answer": final_answer,
        "messages": list(state["messages"]) + [AIMessage(content=f"最终回复：{final_answer}")]
    }

# 4. 构建多智能体协作图
def build_collaboration_graph():
    """构建多智能体协作工作流"""
    graph_builder = StateGraph(CollaborationState)
    
    # 添加节点
    graph_builder.add_node("order_agent", order_agent_node)
    graph_builder.add_node("product_agent", product_agent_node)
    graph_builder.add_node("refund_agent", refund_agent_node)
    graph_builder.add_node("merge_results", merge_results_node)
    
    # 定义工作流：串行执行（退款依赖订单信息）
    graph_builder.add_edge(START, "order_agent")
    graph_builder.add_edge("order_agent", "product_agent")
    graph_builder.add_edge("product_agent", "refund_agent")
    graph_builder.add_edge("refund_agent", "merge_results")
    graph_builder.add_edge("merge_results", END)
    
    # 编译图
    return graph_builder.compile()

# 5. 测试多智能体协作
if __name__ == "__main__":
    collaboration_graph = build_collaboration_graph()
    
    # 测试复杂查询
    print("=== 多智能体协作测试 ===")
    user_query = "我的订单123456是智能手机，现在想退款，请问该怎么处理？"
    result = collaboration_graph.invoke({
        "user_query": user_query,
        "messages": [],
        "collaboration_results": []
    })
    
    print(f"用户问题：{user_query}")
    print(f"\n各智能体执行结果：")
    for i, res in enumerate(result["collaboration_results"], 1):
        print(f"{i}. {res}")
    
    print(f"\n最终整合回复：")
    print(result["final_answer"])