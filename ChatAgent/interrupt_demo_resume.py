# -*- coding: utf-8 -*-
"""程序2（恢復端）：独立程序，开启同一个 sqlite checkpoint，用 LLM 模拟人工客服回覆并恢复执行。

用法：
    python interrupt_demo_resume.py                  # LLM 模拟人工客服生成回复
    python interrupt_demo_resume.py --reply "..."    # 手动指定人工客服回复
"""
import argparse
import json

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from langchain_core.runnables import RunnableConfig

from handoff_graph import build_handoff_graph, pending_interrupt_value, simulated_human_reply

DB_PATH = "./handoff_checkpoints.sqlite"
THREAD_ID = "handoff_demo"


def main() -> None:
    parser = argparse.ArgumentParser(description="模拟人工客服，恢复暂停的转人工流程")
    parser.add_argument("--reply", help="人工客服回复内容（预设由 LLM 模拟生成）")
    args = parser.parse_args()

    with SqliteSaver.from_conn_string(DB_PATH) as checkpointer:
        graph = build_handoff_graph(checkpointer)
        config: RunnableConfig = {"configurable": {"thread_id": THREAD_ID}}

        # 先看看暂停中的交接 payload（让模拟人工客服知道要处理什么）
        handoff = pending_interrupt_value(graph, config)
        print("=== 程序2（恢复端・模拟人工客服）===")
        if handoff is not None:
            print("读取到待处理交接：")
            print(json.dumps(handoff, ensure_ascii=False, indent=2))
        else:
            print("（查不到暂停中的 interrupt，可能尚未执行 pause 程序）")

        human_reply = simulated_human_reply(handoff, override=args.reply)
        print(f"\n人工客服回复：{human_reply}\n")

        # 恢复执行：interrupt() 会回传 resume 的值，节点继续走到 END
        final = graph.invoke(Command(resume={"content": human_reply}), config=config)
        print("=== 恢复后最终结果 ===")
        print(final.get("response"))


if __name__ == "__main__":
    main()
