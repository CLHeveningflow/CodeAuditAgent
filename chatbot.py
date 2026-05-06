from typing import Annotated
from typing_extensions import TypedDict
from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from llmtools.LLMModel import get_openai_model_info
import argparse

# 定义消息类型
class State(TypedDict):
    messages: Annotated[list, add_messages]

def main(model_name: str):
    # 创建状态图
    graph_builder = StateGraph(State)

    model_info = get_openai_model_info(model_name)
    if not model_info:
        print(f"Error: Model '{model_name}' not found in llm.json.")
        return

    # Rename keys for ChatOpenAI compatibility
    if 'openai_api_base' in model_info:
        model_info['base_url'] = model_info.pop('openai_api_base')
    if 'openai_api_key' in model_info:
        model_info['api_key'] = model_info.pop('openai_api_key')

    llm = ChatOpenAI(**model_info)

    def chatbot(state: State):
        return {"messages" : [llm.invoke(state["messages"])]}

    # 添加开始节点
    graph_builder.add_node("chatbot", chatbot)
    graph_builder.add_edge(START, "chatbot")
    graph_builder.add_edge("chatbot", END)

    graph = graph_builder.compile()


    def stream_graph_updates(user_input: str):
        for event in graph.stream({"messages": [{"role": "user", "content": user_input}]}):
            for value in event.values():
                print("Assistant:", value["messages"][-1].content)


    #stream_graph_updates("hello")
    while True:
        try:
            user_input = input("User: ")
            if(user_input.lower() in ["quit", "exit", "q"]):
                print("Goodbye")
                break

            stream_graph_updates(user_input)
        except:
            # fallback if input() is not available
            user_input = "What do you know about LangGraph?"
            print("User: " + user_input)
            stream_graph_updates(user_input)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="A simple chatbot using LangGraph.")
    parser.add_argument("--model", default="DeepSeek", help="The model to use from llm.json (e.g., DeepSeek, Aliyun_Qwen)")
    args = parser.parse_args()
    main(args.model)
