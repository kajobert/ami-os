"""Typed I/O contract validation and deterministic pinned-skill matching."""

from __future__ import annotations

from typing import Any

_TYPE_MAP: dict[str, type | tuple[type, ...]] = {
    "str": str,
    "string": str,
    "int": int,
    "integer": int,
    "float": (int, float),
    "number": (int, float),
    "bool": bool,
    "boolean": bool,
    "dict": dict,
    "object": dict,
    "list": list,
    "array": list,
    "null": type(None),
    "none": type(None),
}


class ContractValidationError(ValueError):
    """Raised when input or output fails typed contract validation."""


def validate_against_schema(data: Any, schema: dict[str, Any], label: str = "payload") -> None:
    """Validate a dict against a simple typed field->type_name schema."""
    if not isinstance(schema, dict):
        return
    if not schema:
        if data is not None and not isinstance(data, dict):
            raise ContractValidationError(f"{label} must be a dict")
        return
    if not isinstance(data, dict):
        raise ContractValidationError(f"{label} must be a dict, got {type(data).__name__}")

    for field, expected_type in schema.items():
        if field not in data:
            raise ContractValidationError(f"{label} missing required field '{field}'")
        val = data[field]
        if isinstance(expected_type, list):
            allowed = tuple(
                t for name in expected_type
                if (t := _TYPE_MAP.get(str(name).lower())) is not None
            )
            if allowed and not (
                isinstance(val, allowed)
                and not (isinstance(val, bool) and int in allowed and bool not in allowed)
            ):
                raise ContractValidationError(
                    f"{label}.{field} expected {expected_type}, got {type(val).__name__}"
                )
        elif isinstance(expected_type, str):
            py_type = _TYPE_MAP.get(expected_type.lower())
            if py_type is not None:
                if py_type is int and isinstance(val, bool):
                    raise ContractValidationError(f"{label}.{field} expected int, got bool")
                if not isinstance(val, py_type):
                    raise ContractValidationError(
                        f"{label}.{field} expected {expected_type}, got {type(val).__name__}"
                    )


def validate_contract_io(
    contract: dict[str, Any] | None,
    task_input: dict[str, Any] | None = None,
    task_output: dict[str, Any] | None = None,
) -> None:
    """Validate task input and/or output against contract schemas."""
    if not contract:
        return
    if task_input is not None and "input_schema" in contract:
        validate_against_schema(task_input, contract["input_schema"], label="input")
    if task_output is not None and "output_schema" in contract:
        validate_against_schema(task_output, contract["output_schema"], label="output")


def match_pinned_skill(
    task_payload: dict[str, Any],
    verified_skills: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """Deterministically match a verified skill by contract name or pinned_skill slug.

    Returns (skill_dict_or_none, status) where status is 'MATCH', 'AMBIGUOUS', or 'MISS'.
    """
    if not isinstance(task_payload, dict) or not verified_skills:
        return None, "MISS"

    pinned_slug = task_payload.get("pinned_skill")
    if pinned_slug:
        matches = [s for s in verified_skills if s.get("slug") == pinned_slug]
        if len(matches) == 1:
            return matches[0], "MATCH"
        if len(matches) > 1:
            return None, "AMBIGUOUS"
        return None, "MISS"

    contract = task_payload.get("contract") or {}
    contract_name = contract.get("name")
    if not contract_name:
        return None, "MISS"

    matches = []
    for skill in verified_skills:
        sp = skill.get("payload") or {}
        sc = sp.get("contract") or {}
        if sc.get("name") == contract_name:
            matches.append(skill)

    if len(matches) == 1:
        return matches[0], "MATCH"
    if len(matches) > 1:
        return None, "AMBIGUOUS"
    return None, "MISS"


_CANON_TYPE = {
    "str": "str",
    "string": "str",
    "int": "int",
    "integer": "int",
    "float": "float",
    "number": "float",
    "bool": "bool",
    "boolean": "bool",
    "list": "list",
    "array": "list",
    "dict": "dict",
    "object": "dict",
    "null": "null",
    "none": "null",
}


def _norm_type_spec(spec: Any) -> Any:
    if isinstance(spec, list):
        return frozenset(_CANON_TYPE.get(str(x).lower(), str(x).lower()) for x in spec)
    return _CANON_TYPE.get(str(spec).lower(), str(spec).lower())


def schemas_compatible(
    task_contract: dict[str, Any] | None,
    skill_contract: dict[str, Any] | None,
) -> bool:
    """Return True if skill_contract's input/output schemas match task_contract's non-empty schemas."""
    tc = task_contract or {}
    sc = skill_contract or {}
    for key in ("output_schema", "input_schema"):
        t_sch = tc.get(key)
        if isinstance(t_sch, dict) and t_sch:
            s_sch = sc.get(key)
            if not isinstance(s_sch, dict) or set(t_sch.keys()) != set(s_sch.keys()):
                return False
            for field, t_type in t_sch.items():
                if _norm_type_spec(t_type) != _norm_type_spec(s_sch[field]):
                    return False
    return True
