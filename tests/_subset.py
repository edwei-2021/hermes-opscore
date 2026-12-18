"""schema 子集驗證器（本地開發備援：環境無 jsonschema 時用）。
支援本 repo schema 實際用到的關鍵字子集；CI 有 jsonschema 時走真驗證。"""
import re

_TYPES = {"object": dict, "array": list, "string": str,
          "integer": int, "number": (int, float), "boolean": bool}


def validate(instance, schema, root=None):
    root = root if root is not None else schema
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/definitions/")
        node = root
        for part in ref.split("/")[1:]:
            node = node[part]
        return validate(instance, node, root)
    t = schema.get("type")
    if t:
        py = _TYPES[t]
        if t == "integer":
            ok = isinstance(instance, int) and not isinstance(instance, bool)
        else:
            ok = isinstance(instance, py) and not (
                t in ("object", "array", "string", "boolean")
                and isinstance(instance, bool) and py is not bool)
        if not ok:
            raise AssertionError(f"type {t}: {instance!r}")
    if "const" in schema and instance != schema["const"]:
        raise AssertionError(f"const {schema['const']}: {instance!r}")
    if "enum" in schema and instance not in schema["enum"]:
        raise AssertionError(f"enum: {instance!r}")
    if t == "string":
        if "pattern" in schema and not re.match(schema["pattern"], instance):
            raise AssertionError(f"pattern {schema['pattern']}: {instance!r}")
        if schema.get("minLength") and len(instance) < schema["minLength"]:
            raise AssertionError("minLength")
    if t == "object" and isinstance(instance, dict):
        for k in schema.get("required", ()):
            if k not in instance:
                raise AssertionError(f"缺必要欄 {k}")
        props = schema.get("properties", {})
        if "propertyNames" in schema:
            for k in instance:
                validate(k, schema["propertyNames"], root)
        ap = schema.get("additionalProperties", True)
        for k, v in instance.items():
            if k in props:
                validate(v, props[k], root)
            elif ap is False:
                raise AssertionError(f"未知欄位 {k}")
            elif isinstance(ap, dict):
                validate(v, ap, root)
        if schema.get("minProperties") and len(instance) < schema["minProperties"]:
            raise AssertionError("minProperties")
    if t == "array" and isinstance(instance, list):
        if "items" in schema:
            for it in instance:
                validate(it, schema["items"], root)
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            raise AssertionError("minimum")
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            raise AssertionError("exclusiveMinimum")
