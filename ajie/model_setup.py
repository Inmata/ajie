"""管理台按需读取主接口的模型列表，只向用户显示可操作的错误提示。"""
from __future__ import annotations

from http.client import HTTPException
import json
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from wxbot_framework.integrations import llm
from wxbot_framework.settings_file import reveal


LIST_TIMEOUT = 5
LIST_LIMIT = 1024 * 1024
MANUAL = "请按服务商提供的模型 ID 手动填写主模型。"


def model_problem(problem) -> str:
    """只依据异常类型和状态码判断。服务端可能在错误正文或地址里回显密钥。"""
    if isinstance(problem, llm.LLMContentBlocked):
        return "模型服务拦截了这次内容，请换个话题再试。"
    if isinstance(problem, llm.LLMFormatError):
        return "接口没有返回完整的聊天正文，请确认模型支持对话，并检查回复长度上限。"
    cause = problem
    if isinstance(problem, llm.LLMError):
        cause = problem.__cause__ or problem.__context__
    code = cause.code if isinstance(cause, HTTPError) else None
    if code == 403:
        return "接口拒绝访问，请确认密钥有权使用该服务和模型。"
    if code == 401 or isinstance(problem, llm.LLMAuthError):
        return "接口认证失败，请核对接口地址，重新填写并保存密钥。"
    if code == 402:
        return "模型服务要求付费，请到服务商后台检查余额和可用额度。"
    if code == 429:
        return "请求过于频繁或额度已用完，请稍后再试或检查服务商额度。"
    if code in (400, 422):
        return "接口拒绝了请求参数，请核对模型 ID，并将推理档位设为默认再试。"
    if code in (404, 405):
        return "找不到聊天接口或模型，请核对服务商的接口根地址和模型 ID。"
    if code and 300 <= code < 400:
        return "接口要求跳转，请直接填写服务商提供的最终接口根地址。"
    if isinstance(cause, URLError):
        cause = cause.reason
    if code in (408, 504) or isinstance(problem, llm.LLMTimeoutError) or isinstance(cause, TimeoutError):
        return "等待模型服务超时，请检查网络和服务状态后重试。"
    if code and code >= 500:
        return "模型服务暂时不可用，请稍后重试或查看服务商的运行状态。"
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "接口证书验证失败，请核对接口域名和系统时间。"
    if isinstance(problem, (llm.LLMConnectionError, OSError, HTTPException)):
        return "无法连接模型服务，请核对接口地址、网络以及本机模型服务是否已启动。"
    return "模型没有完成回复，请核对接口地址、密钥权限和模型 ID。"


def discover_models(store) -> dict:
    options = store.load()["llm"]
    if not options.get("base_url") or not options.get("api_key"):
        raise ValueError("请先保存模型接口地址和密钥，再获取模型列表。")
    key = reveal(options["api_key"])
    deadline = time.monotonic() + LIST_TIMEOUT
    try:
        request = Request(options["base_url"].rstrip("/") + "/models", method="GET")
        request.add_unredirected_header("Authorization", "Bearer " + key)
        with llm.urlopen(request, timeout=LIST_TIMEOUT) as response:
            raw = response.read(LIST_LIMIT + 1)
    except HTTPError as problem:
        problem.close()
        if problem.code in (400, 404, 405, 422, 501):
            raise ValueError("此地址未提供模型列表，请核对接口根地址，或手动填写主模型。") from None
        if problem.code == 403:
            raise ValueError("密钥无权读取模型列表，请检查访问权限或手动填写主模型。") from None
        raise ValueError(model_problem(problem)) from None
    except (OSError, HTTPException) as problem:
        if time.monotonic() >= deadline:
            raise ValueError("获取模型列表超时，请稍后重试或手动填写主模型。") from None
        raise ValueError(model_problem(problem)) from None
    except ValueError:
        raise ValueError("无法发送请求，请检查接口地址和密钥是否完整，有无多余的空格或换行。") from None
    if len(raw) > LIST_LIMIT:
        raise ValueError("模型列表过大。" + MANUAL)
    try:
        result = json.loads(raw)
    except ValueError:
        raise ValueError("接口返回的模型列表格式不兼容。" + MANUAL) from None
    rows = result.get("data") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise ValueError("接口返回的模型列表格式不兼容。" + MANUAL)
    ids = (row.get("id") for row in rows if isinstance(row, dict))
    models = dict.fromkeys(name.strip() for name in ids if isinstance(name, str) and name.strip())
    if not models:
        raise ValueError("接口没有提供可选模型。" + MANUAL)
    return {"models": list(models)}
