"""可替换的同步模型客户端；默认部署无需模型依赖或密钥。"""

import copy
import os
from dataclasses import dataclass, field

import httpx


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class LLMResult:
    text: str
    model: str = ""
    usage: Usage = field(default_factory=Usage)
    cost_cny: float = 0.0


class FakeLLM:
    """用于离线测试；支持固定列表、单条响应和 callable(messages)。"""

    def __init__(self, responses=None):
        self.calls = []
        self._callback = responses if callable(responses) else None
        self._responses = (
            [responses] if isinstance(responses, (str, LLMResult))
            else list(responses) if responses is not None and self._callback is None
            else []
        )

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        self.calls.append(copy.deepcopy(messages))
        if self._callback is not None:
            response = self._callback(messages)
        elif self._responses:
            response = self._responses[min(len(self.calls) - 1, len(self._responses) - 1)]
        else:
            question = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
            response = "FAKE:" + question[:50]
        return response if isinstance(response, LLMResult) else LLMResult(response, model="fake")


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str, *, timeout=60.0, transport=None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.timeout = timeout
        self.transport = transport

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
            response = client.post(
                self.base_url + "/chat/completions",
                headers={"Authorization": "Bearer " + self._api_key},
                json={**kwargs, "model": self.model, "messages": messages},
            )
            response.raise_for_status()
            data = response.json()
        usage = data.get("usage") or {}
        return LLMResult(
            text=data["choices"][0]["message"]["content"], model=data.get("model", self.model),
            usage=Usage(usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)),
        )


class OpenAICompatEmbedder:
    def __init__(self, base_url: str, api_key: str, model: str, *, timeout=60.0, transport=None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self.timeout = timeout
        self.transport = transport

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
            response = client.post(
                self.base_url + "/embeddings",
                headers={"Authorization": "Bearer " + self._api_key},
                json={"model": self.model, "input": texts},
            )
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda item: item["index"])
        if [item["index"] for item in data] != list(range(len(texts))):
            raise ValueError("嵌入接口返回了缺失或重复的向量")
        return [item["embedding"] for item in data]


# 与 lumenkit 使用相同的服务商预设。自定义模型写为 provider:model。
PROVIDERS = {
    "deepseek": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "deepseek-chat"),
    "qwen": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY", "qwen-plus"),
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "gpt-4o-mini"),
    "moonshot": ("https://api.moonshot.cn/v1", "MOONSHOT_API_KEY", "kimi-latest"),
    "zhipu": ("https://open.bigmodel.cn/api/paas/v4", "ZHIPUAI_API_KEY", "glm-4-plus"),
    "siliconflow": ("https://api.siliconflow.cn/v1", "SILICONFLOW_API_KEY", "deepseek-ai/DeepSeek-V3"),
}


def from_spec(spec: str):
    if not spec or spec == "none":
        return None
    if spec == "fake":
        return FakeLLM()
    provider, separator, model = spec.partition(":")
    if provider not in PROVIDERS or (separator and not model):
        raise ValueError("未知模型规格，请使用 provider 或 provider:model")
    base_url, key_env, default_model = PROVIDERS[provider]
    api_key = os.environ.get(key_env, "").strip()
    if not api_key:
        raise ValueError(f"缺少环境变量 {key_env}")
    return OpenAICompatLLM(
        os.environ.get("DOCQA_BASE_URL") or base_url, api_key,
        model if separator else default_model,
    )
