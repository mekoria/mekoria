"""Damaged exports: the validator reports them and never stops with an error."""

import json
import random
import shutil

import pytest
from bag_writer import json_file, seal, write, write_inventory
from honest_cell import DAY, HonestCell
from test_values import mutate, places

from mekoria.validate import Limits, UnsupportedVersion, validate


@pytest.fixture(scope="module")
def exports(tmp_path_factory):
    cell = HonestCell(tmp_path_factory.mktemp("exports"))
    source = cell.source()
    person = cell.person(source, "tanaka@example.com")
    document = cell.document(source, "quote")
    first = cell.version(document, "1", b"1", labels=cell.retention("p", 2 * DAY))
    cell.event(person, first)
    before = cell.export()
    cell.clock += 2 * DAY
    second = cell.version(document, "2", b"2")
    cell.edge(second, first)
    cell.decision(second, person)
    cell.relabel(person, second, {"x-team": "営業"})
    cell.destroy(person, first, retention=True)
    return [before.path, cell.export(before).path]


def damage_bytes(path, rng) -> None:
    data = bytearray(path.read_bytes())
    for _ in range(rng.randint(1, 3)):
        at = rng.randrange(len(data) + 1)
        data[at : at + rng.randrange(4)] = rng.randbytes(rng.randrange(4))
    path.write_bytes(data)


def damage_value(path, rng) -> None:
    """Change a JSON value in the file, so that it is still JSON."""
    texts = path.read_text(encoding="utf-8")
    is_lines = path.suffix == ".jsonl"
    values = [
        json.loads(text) for text in (texts.splitlines() if is_lines else [texts])
    ]
    if not values:
        return
    pool = [container[key] for value in values for container, key in places(value)]
    at = rng.randrange(len(values))
    values[at] = mutate(values[at], pool, rng)
    if is_lines:
        lines = (json.dumps(value, ensure_ascii=False) for value in values)
        write(path, "".join(f"{line}\n" for line in lines))
    elif path.name == "inventory.json":
        write_inventory(path.parent, values[0])
    else:
        write(path, json_file(values[0]))


@pytest.mark.parametrize("seed", range(250))
def test_damage_never_stops_the_validator(seed, exports, tmp_path):
    rng = random.Random(seed)
    copies = [tmp_path / str(number) for number in range(len(exports))]
    for source, target in zip(exports, copies, strict=True):
        shutil.copytree(source, target)
    bag = rng.choice(copies)
    files = sorted(path for path in bag.rglob("*") if path.is_file())
    for path in rng.sample(files, rng.choice([1, 1, 3])):
        if path.suffix in (".json", ".jsonl") and rng.random() < 0.7:
            damage_value(path, rng)
        else:
            rng.choice([damage_bytes, damage_bytes, lambda p, _: p.unlink()])(path, rng)
    if rng.random() < 0.8:
        try:
            seal(bag)
        except (FileNotFoundError, UnicodeDecodeError):
            pass  # The damage is in a tag file.
    limits = Limits(json_bytes=rng.choice([300, 10**6]))

    for chosen in (copies, [copies[0]], [copies[1]]):
        try:
            validate(chosen, limits=limits)
        except UnsupportedVersion:
            pass
