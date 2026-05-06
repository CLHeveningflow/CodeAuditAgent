from langgraph.graph import StateGraph, START, END, MessagesState
from langgraph.graph.message import add_messages
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
import os, sys, uuid, json
from tools import TraceSlice, ParseBugReport, DetectInfo


class BasicAssistant:
    # Default skip list, can be overridden via kwargs or modified directly
    SKIP_WEAKNESS = ['DANGERFUNC_POTENTIAL_S', 'PTR_FIXXEDADDR_PTR_S', 'REDUNDANT_GLOBAL_S', 'UNUSED_VAR_S',
                     'UNUSED_ARG_S', 'WEAK_RAND_S', 'SPECULATIVE_EXECUTION_DATA_LEAK_S', 'UNUSED_VALUE_S']
    
    def __init__(self, llm_openai_model, prompts_path, bug_report, weakness_des, **kwargs):
        self.prompts = None
        # Allow overriding SKIP_WEAKNESS
        if 'skip_weakness' in kwargs:
            self.SKIP_WEAKNESS = kwargs['skip_weakness']

        # Fix for api_base vs base_url parameter
        if 'api_base' in llm_openai_model:
            llm_openai_model['base_url'] = llm_openai_model.pop('api_base')
            
        llm = ChatOpenAI(**llm_openai_model)
        
        self.WEAKNESS_DES = weakness_des
        
        self.get_prompts(prompts_path)
        
        def call_model_with_prompts(state: MessagesState):
            model = self.prompts | llm
            response = model.invoke(state["messages"])
            return {"messages": response}
        
        def call_model(state: MessagesState):
            response = llm.invoke(state["messages"])
            return {"messages": response}

        self.bug_infos = ParseBugReport.parse_bug_info_onetrace(bug_report)
        
        workflow = StateGraph(state_schema=MessagesState)
        
        workflow.add_edge(START, "model")
        workflow.add_node("model", call_model_with_prompts)
        workflow.add_edge("model", END)
        
        memory = MemorySaver()
        self.app = workflow.compile(checkpointer=memory)
        
        thread_id = uuid.uuid4()
        self.config = {"configurable": {"thread_id": thread_id}}
        self.memory = [{"role": "system", "content": self.prompts}]

    def clean_messages(self):
        thread_id = uuid.uuid4()
        self.config = {"configurable": {"thread_id": thread_id}}

    def get_prompts(self, prompt_paths):
        prompts = ""
        # Handle single path string or list of paths
        if isinstance(prompt_paths, str):
            prompt_paths = [prompt_paths]
            
        for prompt_path in prompt_paths:
            if os.path.exists(prompt_path):
                with open(prompt_path, 'r', encoding='utf-8') as f:
                    prompts += f.read() + '\n\n'
            else:
                print(f"Warning: Prompt file {prompt_path} not found.")
                
        self.prompts = ChatPromptTemplate.from_messages(
            [
            ("system", prompts),
                MessagesPlaceholder(variable_name="messages")
            ]
        )
    
    def send_message(self, message=None):
        res = None
        if message is not None:
            message = {"messages": message}
        
        for event in self.app.stream(message, config=self.config, stream_mode="values"):
            if "messages" in event:
                res = event["messages"][-1].content
        return res
    
    def analysis(self, defect_type, code):
        self.clean_messages()
        msg = f'代码片段分析的缺陷类型为: {defect_type}, 代码片段中，假定跟着注释 "// trace" 的代码行是程序的实际执行流。代码片段如下:\n{code}'
        return self.send_message(msg)
        
    def analysis_all(self, source_dirc, function_summary, output_file='analysis_output.json', limit=None):
        """
        Analyzes all bugs found in the report.
        
        Args:
            source_dirc (str): Directory containing source code.
            function_summary (str): Path to the function summary JSON file.
            output_file (str): Path to save the analysis results (JSON format).
            limit (int, optional): Maximum number of bugs to process.
        """
        data = TraceSlice.read_json_to_dict(function_summary)
        
        bug_cnt = 0
        results = []
        
        print(f"Starting analysis. Total bugs found: {len(self.bug_infos)}")
        
        for bug_info in self.bug_infos:
            if bug_info.weak in self.SKIP_WEAKNESS:
                continue
            
            if limit and bug_cnt >= limit:
                print(f"Limit of {limit} bugs reached. Stopping.")
                break
            
            bug_cnt += 1
            print(f"[{bug_cnt}] Processing bug {bug_info.id} ({bug_info.weak})...")
            
            try:
                trace_nodes = TraceSlice.getTraceFunFromBugInfo(bug_info=bug_info, source_dirc=source_dirc)
                code = TraceSlice.get_slice_code(data, trace_nodes)
                
                lines_of_code = len(code.split('\n'))
                if lines_of_code > 100:
                    print(f"Warning: Code snippet is long ({lines_of_code} lines).")
                
                # Get description safely
                defect_desc_list = self.WEAKNESS_DES.get(bug_info.weak, [bug_info.weak])
                defect_desc = ': '.join(defect_desc_list) if isinstance(defect_desc_list, list) else str(defect_desc_list)
                
                # Run analysis
                result_text = self.analysis(defect_desc, code)
                
                # Store result
                results.append({
                    "id": bug_info.id,
                    "weakness": bug_info.weak,
                    "description": defect_desc,
                    "code_snippet": code,
                    "analysis_result": result_text
                })
                
                # Incremental save (optional, but good for long runs)
                # For now, we save at the end.
                
            except Exception as e:
                print(f"Error processing bug {bug_info.id}: {e}")
                import traceback
                traceback.print_exc()
                continue
        
        # Save results to JSON
        try:
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(results, f, indent=4, ensure_ascii=False)
            print(f"Analysis complete. Processed {bug_cnt} bugs. Results saved to {output_file}")
        except Exception as e:
            print(f"Error saving results: {e}")
            
        return results
