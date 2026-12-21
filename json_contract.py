# SPDX-License-Identifier: AGPL-3.0-or-later
"""Версии публичных JSON-документов. Внутренние словари движков остаются без метаданных."""
import json


# У каждого формата свой номер. Совместимое расширение сохраняет номер.
VERSIONS = {
    "bazi": 1, "bazi_reverse": 1, "jyotish": 1, "hd": 1, "gene_keys": 1,
    "matrix": 1, "tibetan": 1, "qimen": 1, "ziwei": 1, "meihua": 1,
    "time_window": 1, "retro_signals": 1, "compat": 1, "cli_error": 1,
    "historical_utc_offset": 1, "web_meta": 1, "web_bazi": 1, "web_error": 1,
}


class SchemaError(ValueError):
    """Документ не подходит этому читателю."""


def versioned(schema, data):
    if "schema" in data or "schema_version" in data:
        raise RuntimeError(f"{schema}: повторная разметка JSON")
    return {"schema": schema, "schema_version": VERSIONS[schema], **data}


def emit(schema, data, *, file=None):
    """Единственная точка сериализации успешного ответа CLI."""
    print(json.dumps(versioned(schema, data), ensure_ascii=False, indent=2), file=file)


def check_header(data, expected, *, allow_legacy=True):
    """Проверить формат. У старых файлов заголовка нет; от запущенного CLI он обязателен."""
    if not isinstance(data, dict):
        raise SchemaError(f"{expected}: нужен JSON-объект")
    if allow_legacy and "schema" not in data and "schema_version" not in data:
        return  # до v0.2.1 включительно; поля по-прежнему проверяет читатель
    if "schema" not in data or "schema_version" not in data:
        raise SchemaError(f"{expected}: нужны оба поля schema и schema_version")
    if data["schema"] != expected:
        raise SchemaError(f"неверная schema: ожидается {expected}")
    version = data["schema_version"]
    if type(version) is not int or version != VERSIONS[expected]:
        raise SchemaError(f"{expected}: неподдерживаемая schema_version, ожидается {VERSIONS[expected]}")


def payload(data, expected, *, allow_legacy=True):
    """Сравнивать только содержимое, не меняя исходный документ."""
    check_header(data, expected, allow_legacy=allow_legacy)
    return {k: v for k, v in data.items() if k not in ("schema", "schema_version")}
