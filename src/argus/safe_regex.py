from __future__ import annotations

import re
from re import _constants, _parser


class UnsafeRegexError(ValueError):
    pass


_REPEAT_OPS = {
    _constants.MAX_REPEAT,
    _constants.MIN_REPEAT,
    _constants.POSSESSIVE_REPEAT,
}


def _walk(subpattern: _parser.SubPattern, *, inside_unbounded_repeat: bool = False, times: int = 1) -> None:
    for operation, argument in subpattern.data:
        if operation in {_constants.GROUPREF, _constants.GROUPREF_EXISTS}:
            raise UnsafeRegexError("backreferences are not allowed")
        if operation in _REPEAT_OPS:
            minimum, maximum, child = argument
            unbounded = maximum == _constants.MAXREPEAT
            if inside_unbounded_repeat:
                raise UnsafeRegexError(
                    "nested repetition inside an unbounded repetition is not allowed"
                )
            if maximum != _constants.MAXREPEAT and maximum > 1000:
                raise UnsafeRegexError("bounded repetition cannot exceed 1000")
            # Every way to share a text between two nested repetitions may be
            # tried; "(?:a{0,20}){0,20}b" already runs for minutes.
            if minimum != maximum and times > 1 and times * min(maximum, 1000) > 100:
                raise UnsafeRegexError("nested repetitions multiply to too many attempts")
            _walk(child, inside_unbounded_repeat=unbounded, times=times * max(1, min(maximum, 1000)))
            continue
        if operation is _constants.SUBPATTERN:
            _walk(argument[-1], inside_unbounded_repeat=inside_unbounded_repeat, times=times)
            continue
        if operation is _constants.BRANCH:
            if inside_unbounded_repeat:
                raise UnsafeRegexError(
                    "alternation inside an unbounded repetition is not allowed"
                )
            for branch in argument[1]:
                _walk(branch, times=times)
            continue
        if operation in {_constants.ASSERT, _constants.ASSERT_NOT, _constants.ATOMIC_GROUP}:
            child = argument[-1] if isinstance(argument, tuple) else argument
            _walk(child, inside_unbounded_repeat=inside_unbounded_repeat, times=times)


def compile_safe_regex(expression: str) -> re.Pattern[str]:
    """Compile the bounded-backtracking subset accepted by Argus rules."""

    parsed = _parser.parse(expression, 0)
    _walk(parsed)
    return re.compile(expression)
