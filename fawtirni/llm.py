"""LLM access. Gemini handles text, voice notes and photos through one API (free tier)."""
import json
import re
import time

from . import config


class LLMError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise


class GeminiLLM:
    def __init__(self, api_key=None, model=None):
        from google import genai
        from google.genai import types
        key = api_key or config.GEMINI_API_KEY
        if not key:
            raise LLMError("GEMINI_API_KEY is not set. Get a free key from Google AI Studio.")
        self.types = types
        # 25 s per request: a stuck call falls through to retry / the fallback model instead of hanging the chat
        self.client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=25_000))
        self.model = model or config.GEMINI_MODEL

    def _call(self, contents, system=None, want_json=False, retries=2, timeout_ms=None, max_models=None):
        cfg = self.types.GenerateContentConfig(
            system_instruction=system,
            temperature=0.1,
            response_mime_type="application/json" if want_json else None,
            http_options=self.types.HttpOptions(timeout=timeout_ms) if timeout_ms else None,
        )
        last = None
        # Free-tier models are sometimes overloaded (503) or rate limited (429):
        # retry, then fall back to the next model in the list.
        models = [self.model] + [m for m in config.GEMINI_FALLBACK_MODELS if m != self.model]
        for model in models[:max_models] if max_models else models:
            for attempt in range(retries):
                try:
                    resp = self.client.models.generate_content(model=model, contents=contents, config=cfg)
                    return resp.text or ""
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    msg = str(exc)
                    if "404" in msg or "NOT_FOUND" in msg:
                        break  # model not available for this key: try the next one
                    time.sleep(1 + attempt)
        raise LLMError(f"LLM call failed: {last}")

    def json(self, prompt: str, system: str) -> dict:
        return _extract_json(self._call(prompt, system=system, want_json=True))

    def transcribe(self, audio: bytes, mime: str = "audio/ogg") -> str:
        part = self.types.Part.from_bytes(data=audio, mime_type=mime)
        # Audio on the free tier can take 20-40 s, so it gets a long timeout and at most 2 attempts
        # (the 25 s default cut every audio call off before the model answered).
        return self._call([part, "اكتب نص هذه الرسالة الصوتية حرفيًا كما قيلت باللهجة الأردنية، بدون أي إضافة أو شرح."],
                          retries=1, timeout_ms=60_000, max_models=2).strip()

    def read_image(self, image: bytes, mime: str = "image/jpeg") -> str:
        part = self.types.Part.from_bytes(data=image, mime_type=mime)
        return self._call([part, "هذه صورة ورقة مبيعات أو فاتورة مكتوبة باليد في محل ملابس. انسخ كل سطر كما هو "
                                 "(الصنف، الكمية، السعر، اسم الزبون إن وجد). إذا كانت كلمة غير واضحة اكتب [غير واضح]. "
                                 "لا تخمّن ولا تضف شرحًا."]).strip()


class ScriptedLLM:
    """Test double: returns pre-written agent steps so the loop can be tested without an API key."""

    def __init__(self, steps, transcript="", image_text=""):
        self.steps = list(steps)
        self.prompts = []
        self.transcript = transcript
        self.image_text = image_text

    def json(self, prompt, system):
        self.prompts.append(prompt)
        if not self.steps:
            return {"reply": "تمام.", "done": True}
        return self.steps.pop(0)

    def transcribe(self, audio, mime="audio/ogg"):
        return self.transcript

    def read_image(self, image, mime="image/jpeg"):
        return self.image_text


class UnavailableLLM:
    """Used when no GEMINI_API_KEY is set: the site still opens (catalog, settings, reports, invoices),
    and chat messages get a clear error instead of crashing the server."""

    def __init__(self, reason: str):
        self.reason = reason

    def json(self, prompt, system):
        raise LLMError(self.reason)

    def transcribe(self, audio, mime="audio/ogg"):
        raise LLMError(self.reason)

    def read_image(self, image, mime="image/jpeg"):
        raise LLMError(self.reason)
