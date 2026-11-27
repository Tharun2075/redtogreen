"""Token pricing: turns token counts into USD from a config table."""

from __future__ import annotations


class Pricing:
    """Price table in USD per million tokens, keyed by model name."""

    def __init__(self, prices: dict[str, dict[str, float]]) -> None:
        self.prices = prices

    def cost(self, model: str, tokens_in: int, tokens_out: int) -> float:
        """Return the cost in USD (6 dp); model "replay" is free; unknown raises ValueError."""
        if model == "replay":
            return 0.0
        if model not in self.prices:
            raise ValueError(f"no price for model: {model!r}")
        p = self.prices[model]
        total = (tokens_in * p["in"] + tokens_out * p["out"]) / 1_000_000
        return round(total, 6)
