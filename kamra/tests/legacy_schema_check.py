"""The partial schema check the daily close tests used before 27 Dec 2026,
kept only so a test can show what it let through (test_wafy_schemas)."""


def check(value, schema, path="$"):
	types = schema.get("type")
	if types:
		types = types if isinstance(types, list) else [types]
		py = {"object": dict, "array": list, "string": str, "integer": int,
		      "null": type(None), "boolean": bool, "number": (int, float)}
		ok = any(isinstance(value, py[t]) and not (t == "integer" and isinstance(value, bool))
		         for t in types)
		assert ok, f"{path}: {value!r} is not {types}"
	if "enum" in schema:
		assert value in schema["enum"], f"{path}: {value!r} not in {schema['enum']}"
	if isinstance(value, dict):
		for k in schema.get("required", []):
			assert k in value, f"{path}: missing {k}"
		for k, sub in (schema.get("properties") or {}).items():
			if k in value:
				check(value[k], sub, f"{path}.{k}")
	if isinstance(value, list) and isinstance(schema.get("items"), dict):
		for i, item in enumerate(value):
			check(item, schema["items"], f"{path}[{i}]")
