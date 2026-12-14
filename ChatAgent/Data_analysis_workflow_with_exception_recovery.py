# -*- coding: utf-8 -*-
"""
Created on Mon Dec 29 10:32:49 2025

@author: liguo
"""
import os
import json
import random
#from dotenv import load_dotenv
from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver
from collections.abc import Mapping
from typing import TypedDict, Optional, Any, cast
from langchain_core.runnables import RunnableConfig

from llm_client import chat as llm_chat

# 加载环境变量
#load_dotenv()

# 1. 定义数据分析状态结构
class DataAnalysisState(TypedDict):
    data: Optional[str]  # 原始数据
    cleaned_data: Optional[str]  # 清洗后数据
    report: Optional[str]  # 分析报告
    error: Optional[str]  # 异常信息
    progress: str  # 进度（read→clean→report→visualize→done）
    visualize_desc: Optional[str]  # 可视化描述

# 3. 定义节点函数（模拟异常；模型调用统一走 llm_client：STRATA / qwen4-35b-a3b）
def read_data(state: DataAnalysisState) -> dict:
    """节点1：读取数据（模拟偶发异常）"""
    # 模拟1/2概率抛出异常
    if random.random() < 0.5:
        raise RuntimeError("数据读取失败：文件不存在")
    
    # 正常执行逻辑
    data = """用户行为数据：
    日期,访问量,转化率,客单价
    2025-12-01,1000,5.2%,199
    2025-12-02,1200,5.5%,210
    2025-12-03,1100,5.3%,205
    """
    return {"data": data, "progress": "data_read", "error": None}

def clean_data(state: DataAnalysisState) -> dict:
    """节点2：数据清洗"""
    if not state["data"]:
        raise ValueError("无原始数据，清洗失败")
    
    # 模拟数据清洗（去除空行、格式化）
    cleaned_data = "\n".join([line.strip() for line in state["data"].split("\n") if line.strip()])
    return {"cleaned_data": cleaned_data, "progress": "data_cleaned", "error": None}

def generate_report(state: DataAnalysisState) -> dict:
    """节点3：生成分析报告"""
    prompt_text = f"""请基于清洗后的用户行为数据生成分析报告：
    数据：{state['cleaned_data']}
    报告要求：包含趋势分析、关键指标解读，字数200字左右。
    报告："""
    report = llm_chat(prompt_text, temperature=0.3)
    return {"report": report, "progress": "report_generated", "error": None}

def visualize_data(state: DataAnalysisState) -> dict:
    """节点4：生成可视化描述（模拟）"""
    visualize_desc = f"可视化图表：访问量趋势折线图、转化率柱状图、客单价饼图"
    return {"progress": "done", "error": None, "visualize_desc": visualize_desc}

# 修复后的读取数据函数（独立定义）
def fixed_read_data(state):
    """修复后的读取数据函数（确保100%成功）"""
    data = """用户行为数据：
    日期,访问量,转化率,客单价
    2025-12-01,1000,5.2%,199
    2025-12-02,1200,5.5%,210
    2025-12-03,1100,5.3%,205
    """
    return {"data": data, "progress": "data_read", "error": None}

# 自定义本地持久化工具函数
def save_state_to_file(state: Mapping[str, Any], thread_id: str, filepath: str = "./analysis_checkpoints"):
    """将状态保存到本地文件"""
    os.makedirs(filepath, exist_ok=True)
    with open(f"{filepath}/{thread_id}.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def load_state_from_file(thread_id: str, filepath: str = "./analysis_checkpoints") -> Optional[dict[str, Any]]:
    """从本地文件加载状态"""
    try:
        with open(f"{filepath}/{thread_id}.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None

# 4. 构建状态机（支持动态替换节点函数）
def build_analysis_graph(checkpointer, read_data_func=read_data):
    """
    构建状态机
    :param checkpointer: 检查点实例
    :param read_data_func: 读取数据的函数（支持动态替换）
    """
    graph_builder = StateGraph(DataAnalysisState)
    
    # 添加节点（使用传入的函数）
    graph_builder.add_node("read_data", read_data_func)
    graph_builder.add_node("clean_data", clean_data)
    graph_builder.add_node("generate_report", generate_report)
    graph_builder.add_node("visualize_data", visualize_data)
    
    # 设置入口和边
    graph_builder.set_entry_point("read_data")
    graph_builder.add_edge("read_data", "clean_data")
    graph_builder.add_edge("clean_data", "generate_report")
    graph_builder.add_edge("generate_report", "visualize_data")
    graph_builder.add_edge("visualize_data", END)
    
    # 编译图
    return graph_builder.compile(checkpointer=checkpointer)

# 5. 异常恢复与断点续跑逻辑
def run_with_recovery():
    # 初始化内存检查点（1.x版本稳定支持）
    checkpointer = MemorySaver()
    
    # 定义唯一任务ID
    thread_id = "analysis_task_001"
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    
    # 尝试从本地加载历史状态
    saved_state = load_state_from_file(thread_id)
    initial_state: DataAnalysisState
    if saved_state:
        initial_state = cast("DataAnalysisState", saved_state)
        print("=== 加载历史状态 ===")
    else:
        # 初始状态
        initial_state = {
            "progress": "init",
            "error": None,
            "data": None,
            "cleaned_data": None,
            "report": None,
            "visualize_desc": None
        }
    
    # ========== 第一次运行（使用原始函数，模拟异常） ==========
    print("=== 第一次运行（模拟异常） ===")
    # 构建包含原始函数的图
    graph = build_analysis_graph(checkpointer, read_data_func=read_data)
    current_state: DataAnalysisState = initial_state
    
    try:
        # 执行图
        current_state = cast("DataAnalysisState", graph.invoke(initial_state, config=config))
        save_state_to_file(current_state, thread_id)
        print("第一次运行成功（未触发异常）")
    except Exception as e:
        print(f"执行异常：{e}")
        # 记录异常状态并保存
        current_state["error"] = str(e)
        current_state["progress"] = "failed"
        save_state_to_file(current_state, thread_id)
    
    # ========== 断点续跑（使用修复后的函数） ==========
    print("\n=== 断点续跑（恢复执行） ===")
    # 构建包含修复后函数的新图（关键：重新编译图）
    recovery_graph = build_analysis_graph(checkpointer, read_data_func=fixed_read_data)
    
    # 从保存的状态恢复执行
    recovery_state = cast("Optional[DataAnalysisState]", load_state_from_file(thread_id))
    if recovery_state and recovery_state.get("progress") == "failed":
        # 重置错误状态，重新执行
        recovery_state["error"] = None
        recovery_state["progress"] = "init"
        
        # 使用修复后的图执行
        final_state = cast("DataAnalysisState", recovery_graph.invoke(recovery_state, config=config))
        
        # 保存最终状态
        save_state_to_file(final_state, thread_id)
    else:
        final_state = recovery_state or current_state
    
    # 输出结果
    print("=== 断点续跑执行结果 ===")
    print(f"进度：{final_state['progress']}")
    print(f"清洗后数据：{final_state['cleaned_data']}")
    print(f"分析报告：{final_state['report']}")
    print(f"可视化描述：{final_state['visualize_desc']}")

# 运行示例
if __name__ == "__main__":
    run_with_recovery()