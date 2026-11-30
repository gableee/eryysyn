"""Fact-check models: "does this passage support this claim?" -> a probability in [0, 1].

Four candidates, all pinned to one exact commit on Hugging Face so the code we run
and the weights we load can't change under us:
- HHEM-2.1-Open (Vectara). Its repo ships its own Python (needs trust_remote_code).
  We don't run it: we rebuild the same model from built-in transformers classes
  (a flan-t5-base encoder with a 2-label head) and load its safetensors weights.
- MiniCheck RoBERTa-Large / DeBERTa-v3-Large / Flan-T5-Large (Tang et al.), with the
  input format of their own inference code (github.com/Liyan06/MiniCheck b58b9fa).

Weights are only ever read as safetensors (plain tensors, no pickled Python).
Each model loads on its first real use, once, and stays in memory (like embed.py).
"""

from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import torch
from huggingface_hub import hf_hub_download
from safetensors.torch import load_file
from transformers import (
    AutoConfig,
    AutoModelForSeq2SeqLM,
    AutoModelForSequenceClassification,
    AutoTokenizer,
    T5ForTokenClassification,
)

from app.rag.models import load_pinned  # pinned commit, local cache first (no network on a warm load)

MAX_TOKENS = 512  # all four were trained on inputs of at most 512 tokens
BATCH_SIZE = 16


@dataclass(frozen=True)
class CheckerSpec:
    name: str
    repo: str
    revision: str  # full 40-hex commit


CHECKERS: dict[str, CheckerSpec] = {
    spec.name: spec
    for spec in [
        CheckerSpec("hhem-2.1-open", "vectara/hallucination_evaluation_model",
                    "de9a5e6ba9ba49531a022dba17e35ffeb2a6fad8"),
        CheckerSpec("minicheck-roberta-large", "lytang/MiniCheck-RoBERTa-Large",
                    "b773ffe285110d560f3261ad1f0183f14a954d5f"),
        CheckerSpec("minicheck-deberta-v3-large", "lytang/MiniCheck-DeBERTa-v3-Large",
                    "60c4e0825ae044a6193ba811c5712c37548636a0"),
        CheckerSpec("minicheck-flan-t5-large", "lytang/MiniCheck-Flan-T5-Large",
                    "5294ece54f6e7a4445bf86cd20250df6e1ce9548"),
    ]
}

# HHEM's model shape and tokenizer come from flan-t5-base, so that is pinned too.
HHEM_BASE = CheckerSpec("flan-t5-base", "google/flan-t5-base", "7bcac572ce56db69c1ea7c8af255c5d7c9672fc2")
HHEM_PROMPT = "<pad> Determine if the hypothesis is true given the premise?\n\nPremise: {text1}\n\nHypothesis: {text2}"

# MiniCheck-Flan-T5 answers with one token: id 3 = "not supported", id 209 = "supported".
T5_NO, T5_YES = 3, 209


class Checker(Protocol):
    spec: CheckerSpec
    max_tokens: int

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        """(passage, claim) pairs -> P(the passage supports the claim), each in [0, 1].

        NaN = "could not be scored": the pair's real model input is longer than
        max_tokens (it is never cut, because cutting the end cuts the claim, and it is
        not sent to the model), or the model itself returned NaN. Callers treat NaN as
        "not supported"; it is never turned into 0.0 here.
        """
        ...

    def fits(self, passage: str, claim: str) -> bool:
        """Whether the pair's real model input (prompt, separators, special tokens
        included) is at most max_tokens, i.e. whether score() will score it."""
        ...

    def count_tokens(self, text: str) -> int:
        """Tokens in text by this checker's own tokenizer, without special tokens."""
        ...


# Measured 2026-11-28 on the HHEM README pairs: fp32 gives the published scores exactly,
# fp16 drifts up to 0.19 (0.834 instead of 0.647; T5 is known to lose precision in fp16).
FULL_PRECISION_ONLY = {"hhem-2.1-open"}


def _device_and_dtype(name: str) -> tuple[torch.device, torch.dtype]:
    # Half precision on the GPU (half the memory) unless it changes the scores;
    # full precision on the CPU, where fp16 is slow or unsupported.
    if not torch.cuda.is_available():
        return torch.device("cpu"), torch.float32
    if name in FULL_PRECISION_ONLY:
        return torch.device("cuda"), torch.float32
    return torch.device("cuda"), torch.float16


@lru_cache(maxsize=None)
def _load_tokenizer(name: str):
    if name == "hhem-2.1-open":
        return load_pinned(AutoTokenizer.from_pretrained, HHEM_BASE.repo, revision=HHEM_BASE.revision)
    spec = CHECKERS[name]
    return load_pinned(AutoTokenizer.from_pretrained, spec.repo, revision=spec.revision, use_fast=True)


@lru_cache(maxsize=None)
def _load_model(name: str) -> torch.nn.Module:
    spec = CHECKERS[name]
    device, dtype = _device_and_dtype(name)
    if name == "hhem-2.1-open":
        model = _build_hhem(spec)
    elif name == "minicheck-flan-t5-large":
        model = load_pinned(AutoModelForSeq2SeqLM.from_pretrained,
                            spec.repo, revision=spec.revision, use_safetensors=True)
    else:
        model = load_pinned(AutoModelForSequenceClassification.from_pretrained,
                            spec.repo, revision=spec.revision, use_safetensors=True)
    return model.to(device=device, dtype=dtype).eval()


def _build_hhem(spec: CheckerSpec) -> torch.nn.Module:
    # Same as HHEM's own modeling_hhem_v2.py: T5ForTokenClassification(flan-t5-base config),
    # stored under the attribute "t5", so its weight names start with "t5.".
    model = T5ForTokenClassification(
        load_pinned(AutoConfig.from_pretrained, HHEM_BASE.repo, revision=HHEM_BASE.revision))
    weights = load_file(load_pinned(hf_hub_download, spec.repo, "model.safetensors", revision=spec.revision))
    weights = {key.removeprefix("t5."): value for key, value in weights.items()}
    # The encoder's word table IS the shared one (the same tensor, "tied"), so the file
    # stores it once, as shared.weight. Name it under both keys so strict loading works.
    weights.setdefault("transformer.encoder.embed_tokens.weight", weights["transformer.shared.weight"])
    model.load_state_dict(weights, strict=True)  # strict: every weight present, none extra
    assert model.transformer.encoder.embed_tokens.weight is model.transformer.shared.weight
    return model


def unload_checkers() -> None:
    """Forget every loaded model (frees GPU memory). The next score() loads again."""
    _load_model.cache_clear()
    _load_tokenizer.cache_clear()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


class _Adapter:
    max_tokens = MAX_TOKENS

    def __init__(self, spec: CheckerSpec):
        self.spec = spec

    def count_tokens(self, text: str) -> int:
        return len(_load_tokenizer(self.spec.name).encode(text, add_special_tokens=False))

    def fits(self, passage: str, claim: str) -> bool:
        tokenizer = _load_tokenizer(self.spec.name)
        return self._fits(tokenizer, self._text(tokenizer, passage, claim))

    def _fits(self, tokenizer, text: str) -> bool:
        # Tokenized exactly as the model will see it (special tokens on), never truncated.
        return len(tokenizer(text)["input_ids"]) <= self.max_tokens

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        if not pairs:
            return []
        tokenizer = _load_tokenizer(self.spec.name)
        texts = [self._text(tokenizer, passage, claim) for passage, claim in pairs]
        scores = [float("nan")] * len(texts)  # too long = could not be scored
        fitting = [i for i, text in enumerate(texts) if self._fits(tokenizer, text)]
        if not fitting:
            return scores
        model = _load_model(self.spec.name)
        for b in range(0, len(fitting), BATCH_SIZE):
            batch = fitting[b:b + BATCH_SIZE]
            for i, probability in zip(batch, self._run(tokenizer, model, [texts[i] for i in batch])):
                scores[i] = probability
        return scores

    def _run(self, tokenizer, model, texts: list[str]) -> list[float]:
        # Every text fits max_tokens already, so nothing is ever truncated.
        inputs = tokenizer(texts, padding=True, return_tensors="pt").to(model.device)
        with torch.inference_mode():
            return self._support(model, inputs).float().cpu().tolist()


class _HHEM(_Adapter):
    def _text(self, tokenizer, passage: str, claim: str) -> str:
        return HHEM_PROMPT.format(text1=passage, text2=claim)

    def _support(self, model, inputs) -> torch.Tensor:
        logits = model(**inputs).logits[:, 0, :]  # the label read at the first token
        return torch.softmax(logits.float(), dim=-1)[:, 1]


class _MiniCheckEncoder(_Adapter):
    def _text(self, tokenizer, passage: str, claim: str) -> str:
        return passage + tokenizer.eos_token + claim

    def _support(self, model, inputs) -> torch.Tensor:
        return torch.softmax(model(**inputs).logits.float(), dim=-1)[:, 1]


class _MiniCheckT5(_Adapter):
    def _text(self, tokenizer, passage: str, claim: str) -> str:
        return "predict: " + passage + tokenizer.eos_token + claim

    def _support(self, model, inputs) -> torch.Tensor:
        # One decoder step from the start token (id 0), compare "no" vs "yes".
        start = torch.zeros((inputs["input_ids"].size(0), 1), dtype=torch.long, device=model.device)
        logits = model(**inputs, decoder_input_ids=start).logits[:, 0, :]
        return torch.softmax(logits[:, [T5_NO, T5_YES]].float(), dim=-1)[:, 1]


_ADAPTERS = {
    "hhem-2.1-open": _HHEM,
    "minicheck-roberta-large": _MiniCheckEncoder,
    "minicheck-deberta-v3-large": _MiniCheckEncoder,
    "minicheck-flan-t5-large": _MiniCheckT5,
}


@lru_cache(maxsize=None)
def load_checker(name: str) -> Checker:
    """The checker called name. Cheap: its model loads on the first score() with a pair that fits."""
    return _ADAPTERS[name](CHECKERS[name])
