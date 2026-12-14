# -*- coding: utf-8 -*-
"""程序1（暫停端）：执行图到 transfer_to_human_interrupt 暂停，把状态写入 sqlite 后结束。

用法：python interrupt_demo_pause.py
"""
import json

from langgraph.checkpoint.sqlite import SqliteSaver

from handoff_graph import build_handoff_graph, HandoffState

DB_PATH = "./handoff_checkpoints.sqlite"
THREAD_ID = "handoff_demo"


def main() -> None:
    with SqliteSaver.from_conn_string(DB_PATH) as checkpointer:
        graph = build_handoff_graph(checkpointer)
        state: HandoffState = {
            "user_input": "我的订单退款迟迟没到账，找了机器人也没解决！",
            "intent": "other",
        }
        result = graph.invoke(state, config={"configurable": {"thread_id": THREAD_ID}})

        if isinstance(result, dict) and "__interrupt__" in result:
            intr = result["__interrupt__"][0]
            print("=== 程序1（暂停端）===")
            print("图已在 transfer_to_human_interrupt 暂停，交接 payload：")
            print(json.dumps(getattr(intr, "value", intr), ensure_ascii=False, indent=2))
            print(f"\n状态已存到 {DB_PATH}（thread_id={THREAD_ID}）")
            print("接着执行另一个程序恢复：python interrupt_demo_resume.py")
        else:
            print("未暂停，结果：", result)


if __name__ == "__main__":
    main()
