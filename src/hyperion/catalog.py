from importlib import resources

import yaml

from hyperion.models import KnobSpec, Layer


class Catalog:
    def __init__(self, specs: list[KnobSpec]):
        self._specs = {s.name: s for s in specs}
        if len(self._specs) != len(specs):
            raise ValueError("duplicate knob names in catalog")

    def get(self, name: str) -> KnobSpec | None:
        return self._specs.get(name)

    def names(self) -> list[str]:
        return sorted(self._specs)

    def all(self) -> list[KnobSpec]:
        return [self._specs[n] for n in self.names()]

    def search(self, query: str, layer: Layer | None = None, limit: int = 8) -> list[KnobSpec]:
        words = [w for w in query.lower().split() if w]
        scored = []
        for spec in self.all():
            if layer is not None and spec.layer != layer:
                continue
            text = f"{spec.name} {spec.description}".lower().replace("_", " ")
            score = sum(text.count(w) for w in words) if words else 1
            if score > 0:
                scored.append((score, spec.name, spec))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [t[2] for t in scored[:limit]]


def load_catalog(text: str | None = None) -> Catalog:
    if text is None:
        text = resources.files("hyperion").joinpath("data/knobs.yaml").read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, list):
        raise ValueError("knob catalog must be a list")
    specs = [KnobSpec.model_validate(r) for r in raw]
    for s in specs:
        _check_spec(s)
    return Catalog(specs)


def _check_spec(spec: KnobSpec) -> None:
    if spec.kind == "int":
        if spec.minimum is None or spec.maximum is None or spec.minimum > spec.maximum:
            raise ValueError(f"{spec.name}: int knobs need minimum <= maximum")
        if spec.max_step_pct is None and spec.max_step_abs is None:
            raise ValueError(f"{spec.name}: int knobs need a step limit")
    if spec.kind == "enum" and not spec.choices:
        raise ValueError(f"{spec.name}: enum knobs need choices")


APPLY_FIRST = ("emulator_pin",)
APPLY_LAST = ("vhost_pin",)


def apply_order(values):
    def rank(item):
        (knob, target), _ = item
        return (0 if knob in APPLY_FIRST else 2 if knob in APPLY_LAST else 1, knob, target)

    return sorted(values.items(), key=rank)
