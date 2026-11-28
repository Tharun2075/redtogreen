"""Ref names that reach the trigger must be plain names, whole string checked."""

from __future__ import annotations

import pytest

from redtogreen.trigger import valid_ref


@pytest.mark.parametrize("ref", ["scenario/x\n", "main\n", "-x", "a..b", "scenario/-x", "a;rm", ""])
def test_bad_ref_refused(ref):
    assert not valid_ref(ref)


@pytest.mark.parametrize("ref", ["scenario/x", "main", "v1.2", "0" * 40])
def test_plain_ref_accepted(ref):
    assert valid_ref(ref)
