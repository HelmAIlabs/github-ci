"""Versioned manifest contract shared by independent sync engines.

Canonical source: github-env-sync/scripts/config_contract.py.
github-ci vendors this file byte-for-byte; no runtime dependency is implied.
"""
import fnmatch
from pathlib import Path
import re
from urllib.parse import urlsplit

KEY = re.compile(r"[A-Z_][A-Z0-9_]*")
VALIDATOR_TYPES = {
    "required",
    "minLength",
    "maxLength",
    "pattern",
    "prefix",
    "suffix",
    "httpsUrl",
    "enum",
}


class Invalid(Exception):
    pass


def check(ok, message):
    if not ok:
        raise Invalid(message)


def relative_path(value, label):
    check(isinstance(value, str) and value, f"Invalid {label}")
    path = Path(value)
    check(
        not path.is_absolute() and ".." not in path.parts,
        f"Invalid {label}",
    )
    return value


def string_patterns(value, label, *, allow_empty=False):
    values = [value] if isinstance(value, str) else value
    check(
        isinstance(values, list)
        and (allow_empty or values)
        and all(isinstance(item, str) and item for item in values),
        f"Invalid {label}",
    )
    return values


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, "Duplicate manifest property: " + key)
        result[key] = value
    return result


def validate_manifest_rules(rules):
    check(isinstance(rules, list), "Invalid validators")
    for rule in rules:
        check(isinstance(rule, dict), "Invalid validator")
        check(
            set(rule) <= {"match", "type", "value", "required"},
            "Invalid validator",
        )
        string_patterns(rule.get("match"), "validator match")
        check(rule.get("type") in VALIDATOR_TYPES, "Unknown validator type")
        check(
            "required" not in rule or type(rule["required"]) is bool,
            "Invalid validator required flag",
        )
    return rules


def matches_patterns(key, patterns):
    return any(fnmatch.fnmatchcase(key, pattern) for pattern in patterns)


def select_route(plan, route):
    include = route.get("include", ["*"])
    exclude = route.get("exclude", [])
    return {
        key: value
        for key, value in plan.items()
        if matches_patterns(key, include)
        and not matches_patterns(key, exclude)
    }


def rule_value(rule, environment):
    value = rule.get("value")
    if isinstance(value, dict):
        check(
            environment in value,
            f"Validator {rule['type']} has no value for {environment}",
        )
        value = value[environment]
    return value


def prefix_values(rule, environment):
    value = rule_value(rule, environment)
    values = [value] if isinstance(value, str) else value
    check(
        isinstance(values, list)
        and values
        and all(isinstance(item, str) and item for item in values),
        f"Invalid {rule['type']} validator",
    )
    return values


def validate_rules(rules, allowed_keys, plan, environment):
    for rule in rules:
        matched = [
            key
            for key in allowed_keys
            if matches_patterns(
                key,
                string_patterns(rule["match"], "validator match"),
            )
        ]
        if not matched:
            continue
        kind = rule["type"]
        if kind == "required" or rule.get("required") is True:
            for key in matched:
                check(key in plan, "Missing required " + key)
        candidates = [
            (key, plan[key][1].strip()) for key in matched if key in plan
        ]
        if kind == "required":
            continue
        if kind in ("minLength", "maxLength"):
            limit = rule_value(rule, environment)
            check(
                type(limit) is int and 0 <= limit <= 49152,
                f"Invalid {kind} validator",
            )
            for key, value in candidates:
                if kind == "minLength":
                    check(
                        len(value) >= limit,
                        f"{key} must contain at least {limit} characters",
                    )
                else:
                    check(
                        len(value) <= limit,
                        f"{key} must contain at most {limit} characters",
                    )
        elif kind == "pattern":
            pattern = rule_value(rule, environment)
            check(
                isinstance(pattern, str) and pattern,
                "Invalid pattern validator",
            )
            try:
                compiled = re.compile(pattern)
            except re.error:
                raise Invalid("Invalid pattern validator") from None
            for key, value in candidates:
                check(
                    compiled.fullmatch(value) is not None,
                    f"{key} failed pattern validation",
                )
        elif kind in ("prefix", "suffix"):
            choices = prefix_values(rule, environment)
            for key, value in candidates:
                if kind == "prefix":
                    ok = any(
                        value.startswith(choice)
                        and value[len(choice) :].strip()
                        for choice in choices
                    )
                else:
                    ok = any(
                        value.endswith(choice)
                        and value[: -len(choice)].strip()
                        for choice in choices
                    )
                check(
                    ok,
                    f"{key} failed {kind} validation for {environment}",
                )
        elif kind == "httpsUrl":
            for key, value in candidates:
                url = urlsplit(value)
                check(
                    url.scheme == "https"
                    and url.hostname
                    and url.username is None
                    and not re.search(r"\s", value)
                    and url.port != 0,
                    f"{key} failed HTTPS URL validation",
                )
        elif kind == "enum":
            allowed = rule_value(rule, environment)
            check(
                isinstance(allowed, list)
                and allowed
                and all(isinstance(item, str) for item in allowed),
                "Invalid enum validator",
            )
            for key, value in candidates:
                check(value in allowed, f"{key} failed enum validation")
