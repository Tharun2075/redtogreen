"""`redtogreen trap` replays the trap run's own answers and can run a subset of cases."""
from pathlib import Path

from redtogreen import cli, trap_adapter

ROOT = Path(__file__).resolve().parent.parent


def test_trap_replays_recorded_trap_answers():
    args = cli.build_parser().parse_args(["trap"])
    assert Path(args.answers) == cli.TRAP_ANSWERS == Path("replays/trap-answers.json")
    assert (ROOT / cli.TRAP_ANSWERS).exists()
    demo = cli.build_parser().parse_args(["demo"])
    assert Path(demo.answers) == cli.DEFAULT_ANSWERS


def test_only_selects_by_id_or_glob():
    pack = trap_adapter.load_pack(ROOT / "trap_pack/traps")
    own = trap_adapter.load_own(ROOT / "tests/trap_own")
    assert trap_adapter.select(pack, []) == pack
    picked = trap_adapter.select(pack + own, ["20-cold-room-sensors"])
    assert [i.id for i in picked] == ["20-cold-room-sensors"]
    assert trap_adapter.select(pack + own, ["[0-9]*"]) == pack
    assert trap_adapter.select(own, ["no-such-case"]) == []


def test_only_refuses_report(capsys):
    args = cli.build_parser().parse_args(["trap", "--only", "own-01*", "--report", "--backend", "subprocess"])
    assert trap_adapter.main(args) == 2
    assert "--report needs the full run" in capsys.readouterr().err
