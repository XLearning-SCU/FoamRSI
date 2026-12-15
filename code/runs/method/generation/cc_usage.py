"""CC input usage reporting for evolution sessions, including automatic compaction."""

from rsi.protocol.anthropic import AnthropicTransformer


class CountedStream:
    def __init__(self, delegate, estimate, convert):
        self.delegate = delegate
        self.estimate = estimate
        self.convert = convert
        self.usage = None

    def process_chunk(self, chunk, is_first=False):
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        events = self.delegate.process_chunk(chunk, is_first=is_first)
        for event in events:
            if event["type"] == "message_start":
                event["message"]["usage"] = (
                    self.convert(self.usage)
                    if self.usage and self.usage.get("prompt_tokens", 0) > 0
                    else {"input_tokens": self.estimate, "output_tokens": 0}
                )
        return events

    def finalize(self):
        events = self.delegate.finalize()
        for event in events:
            if event["type"] == "message_delta" and self.usage:
                event["usage"] = self.convert(self.usage)
        return events


class CountedTransformer(AnthropicTransformer):
    def create_stream_state(self, original_request):
        from rsi.gateway import input_token_estimate

        estimate = input_token_estimate(self.transform_request(original_request))
        return CountedStream(
            super().create_stream_state(original_request), estimate, self._usage_to_anthropic
        )
