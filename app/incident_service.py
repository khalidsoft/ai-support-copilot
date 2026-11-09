from openai import AsyncOpenAI

from app.models import IncidentAnalysis


SYSTEM_PROMPT = """
You are an enterprise incident triage assistant. Analyze the incident description
and produce a concise structured assessment.

Never claim that a root cause is confirmed. Focus on possible causes and safe,
non-destructive diagnostic steps. Always require human review.
"""


class IncidentAnalyzer:
    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key
        self._client = AsyncOpenAI(api_key=api_key or "not-configured")
        self._model = model

    async def analyze(self, description: str) -> IncidentAnalysis:
        if not self._api_key or self._api_key == "replace-with-your-api-key":
            raise RuntimeError("OPENAI_API_KEY is not configured")
        response = await self._client.responses.parse(
            model=self._model,
            input=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": description},
            ],
            text_format=IncidentAnalysis,
        )
        result = response.output_parsed
        if result is None:
            raise RuntimeError("OpenAI did not return a structured analysis")
        result.requires_human_review = True
        return result
