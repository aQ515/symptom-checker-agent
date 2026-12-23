"""流水线包装：Neo4j 不可用时降级为通用模式，避免请求失败。

检索层故障时用空结果继续走大模型，回答中标注未使用知识图谱。
"""
import time

from agents.perception import perceive
from agents.diagnosis_agent import diagnose
from agents.report import generate_report, stream_report
from neo4j_tools.retriever import _empty_result


def run_pipeline_safe(user_text: str, verbose: bool = False, engine: str = None,
                      on_token=None, on_stage=None) -> dict:
    """统一入口：按 engine 选 LangGraph 状态图或原四角色流水线。

    on_token 为逐句回调、on_stage 为阶段进度回调，均由工作线程调用
    （main.py 用线程安全队列转发到 SSE）。
    """
    from config import settings

    # 记录是否已有句子下发：若流式已开始后发生异常，不能静默回退重跑，
    # 否则前端会收到两段拼接的报告。
    emitted = [False]

    def emit(text):
        if on_token:
            emitted[0] = True
            on_token(text)

    def stage(payload):
        if on_stage:
            on_stage(payload)

    engine = engine or settings.AGENT_ENGINE
    if engine == "langgraph":
        try:
            from backend.graph_flow import run_graph
            result = run_graph(user_text, on_token=emit, on_stage=stage)
            result["degraded"] = False
            return result
        except Exception:
            if emitted[0]:
                raise
            # LangGraph 不可用时回退到原流水线（保证服务不中断）
            pass

    t0 = time.time()

    try:
        from agents.pipeline import run_pipeline
        result = run_pipeline(user_text, verbose=verbose, on_token=emit, on_stage=stage)
        result["degraded"] = False
        return result
    except Exception as e:
        if emitted[0]:
            raise
        # 图谱不可用：空检索结果继续走诊断 + 报告
        # perceive 只在此降级分支需要，成功路径避免多烧一次大模型调用
        query = perceive(user_text)
        empty = _empty_result(f"知识图谱暂不可用，已切换通用模式（{str(e)[:60]}）")
        diag = diagnose(user_text, retrieval=empty)
        report = stream_report(diag, on_sentence=emit)
        return {
            "input": user_text,
            "perception": query,
            "retrieval_hit": False,
            "retrieval": empty,
            "diagnosis": diag,
            "report": report,
            "degraded": True,
            "timing": {"total_s": round(time.time() - t0, 2)},
        }
