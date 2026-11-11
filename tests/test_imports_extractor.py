"""受限 extractor：编码/大小/JSON/根类型、封套深度、候选数硬错误、无深搜。"""

from __future__ import annotations

import json
import unittest

from app.imports import (
    MAX_CANDIDATES,
    MAX_IMPORT_BYTES,
    MAX_PARSE_DEPTH,
    ImportFailure,
    ImportLimits,
    RawRecord,
)
from app.imports.extractor import (
    decode_json,
    decode_text,
    extract_json,
    extract_records,
)


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def _token(index: int) -> str:
    return f"fake-access-token-{index}"


class LimitsModelTests(unittest.TestCase):
    def test_fixed_defaults_and_maxima(self) -> None:
        self.assertEqual(MAX_IMPORT_BYTES, 8 * 1024 * 1024)
        self.assertEqual(MAX_PARSE_DEPTH, 4)
        self.assertEqual(MAX_CANDIDATES, 1000)
        limits = ImportLimits()
        self.assertEqual(limits.max_bytes, MAX_IMPORT_BYTES)
        self.assertEqual(limits.max_depth, MAX_PARSE_DEPTH)
        self.assertEqual(limits.max_candidates, MAX_CANDIDATES)

    def test_limits_can_only_be_tightened(self) -> None:
        self.assertEqual(ImportLimits(max_bytes=1).max_bytes, 1)
        for kwargs in (
            {"max_bytes": 0},
            {"max_bytes": MAX_IMPORT_BYTES + 1},
            {"max_depth": 0},
            {"max_depth": MAX_PARSE_DEPTH + 1},
            {"max_candidates": 0},
            {"max_candidates": MAX_CANDIDATES + 1},
            {"max_depth": True},
            {"max_bytes": 1.5},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    ImportLimits(**kwargs)


class DecodeTests(unittest.TestCase):
    def test_utf8_and_utf8_sig(self) -> None:
        payload = {"access_token": _token(1)}
        self.assertEqual(decode_json(_json(payload)), payload)
        self.assertEqual(decode_json(b"\xef\xbb\xbf" + _json(payload)), payload)
        self.assertEqual(decode_text(b"\xef\xbb\xbfabc"), "abc")

    def test_rejects_non_bytes_utf16_and_invalid_utf8(self) -> None:
        cases = (
            "not bytes",
            json.dumps({"access_token": _token(1)}).encode("utf-16"),
            b"\xff\xfe{\x00",
        )
        for raw in cases:
            with self.subTest(raw_type=type(raw).__name__):
                with self.assertRaises(ImportFailure) as ctx:
                    decode_json(raw)
                self.assertEqual(ctx.exception.code, "invalid_encoding")
                self.assertNotIn("access_token", str(ctx.exception))

    def test_empty_and_oversize_are_safe_errors(self) -> None:
        with self.assertRaises(ImportFailure) as ctx:
            decode_json(b"")
        self.assertEqual(ctx.exception.code, "empty_input")

        limits = ImportLimits(max_bytes=8)
        with self.assertRaises(ImportFailure) as ctx:
            decode_json(b'{"access_token":"x"}', limits)
        self.assertEqual(ctx.exception.code, "too_large")
        self.assertNotIn("access_token", str(ctx.exception))

    def test_invalid_json_and_root_type_hide_raw_content(self) -> None:
        sentinel = "SENSITIVE-RAW-CONTENT"
        for raw, code in (
            (b'{"access_token": "' + sentinel.encode() + b'"', "invalid_json"),
            (b'["x",]', "invalid_json"),
            (_json(sentinel), "invalid_root"),
            (b"null", "invalid_root"),
            (b"42", "invalid_root"),
        ):
            with self.subTest(code=code):
                with self.assertRaises(ImportFailure) as ctx:
                    decode_json(raw)
                self.assertEqual(ctx.exception.code, code)
                self.assertNotIn(sentinel, str(ctx.exception))
                self.assertNotIn(sentinel, repr(ctx.exception))
                self.assertNotIn(raw.decode("utf-8", "ignore"), str(ctx.exception))


class ExtractionShapeTests(unittest.TestCase):
    def test_root_object_and_array(self) -> None:
        single = extract_records({"access_token": _token(1)})
        self.assertEqual([record.path for record in single.records], ["$"])
        self.assertEqual(single.records[0].index, 0)

        array = extract_records(
            [
                {"accessToken": _token(1)},
                {"access_token": _token(2)},
            ]
        )
        self.assertEqual(
            [record.path for record in array.records], ["$[0]", "$[1]"]
        )
        self.assertEqual([record.index for record in array.records], [0, 1])

    def test_all_three_wrapper_keys(self) -> None:
        for wrapper in ("accounts", "items", "data"):
            with self.subTest(wrapper=wrapper):
                result = extract_records(
                    {wrapper: [{"access_token": _token(1)}]}
                )
                self.assertEqual(len(result.records), 1)
                self.assertEqual(result.records[0].path, f"$.{wrapper}[0]")

    def test_nested_credentials_is_a_candidate(self) -> None:
        result = extract_records(
            {"accounts": [{"credentials": {"access_token": _token(1)}}]}
        )
        self.assertEqual(len(result.records), 1)

    def test_only_explicit_markers_create_candidates(self) -> None:
        ignored = (
            {"refresh_token": "fake-refresh"},
            {"email": "fake@example.test"},
            {"credentials": "not-an-object"},
            {"credentials": []},
            {"token": "fake-token"},
            {"auth": "fake-auth"},
            {"key": "fake-key"},
            {"session": "fake-session"},
            {"cookie": "fake-cookie"},
        )
        result = extract_records(list(ignored))
        self.assertEqual(result.records, ())
        self.assertGreaterEqual(result.skipped, len(ignored))

    def test_unknown_keys_are_never_scanned(self) -> None:
        sentinel = "SENSITIVE-HIDDEN-TOKEN"
        result = extract_records(
            {"config": {"nested": {"deep": {"access_token": sentinel}}}}
        )
        self.assertEqual(result.records, ())
        self.assertNotIn(sentinel, repr(result))

    def test_candidate_object_with_known_wrapper_keeps_both(self) -> None:
        # 同一对象既是候选又含已知封套：候选保留，且继续仅遍历已知封套。
        result = extract_records(
            {
                "access_token": _token(0),
                "items": [
                    {
                        "access_token": _token(1),
                        "data": [{"access_token": _token(2)}],
                    }
                ],
            }
        )
        self.assertEqual(
            [record.path for record in result.records],
            ["$", "$.items[0]", "$.items[0].data[0]"],
        )
        self.assertEqual([record.index for record in result.records], [0, 1, 2])
        self.assertEqual(result.skipped, 0)

    def test_self_candidate_still_obeys_depth_limit(self) -> None:
        value = {
            "data": {
                "accounts": {
                    "items": {
                        "data": {
                            "access_token": _token(0),
                            "accounts": [{"access_token": _token(1)}],
                        }
                    }
                }
            }
        }
        with self.assertRaises(ImportFailure) as ctx:
            extract_records(value)
        self.assertEqual(ctx.exception.code, "depth_exceeded")

    def test_self_candidate_does_not_count_as_skipped(self) -> None:
        result = extract_records({"access_token": _token(0), "unknown": {"a": 1}})
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.skipped, 0)

    def test_wrapper_depth_limit_is_hard(self) -> None:
        # 四层固定封套允许；第五层直接失败，不截断。
        four = _json(
            {
                "data": {
                    "accounts": {
                        "items": {
                            "data": [{"access_token": _token(1)}]
                        }
                    }
                }
            }
        )
        result = extract_json(four)
        self.assertEqual(result.records[0].path, "$.data.accounts.items.data[0]")

        five = {
            "data": {
                "accounts": {
                    "items": {
                        "data": {
                            "accounts": [{"access_token": _token(1)}]
                        }
                    }
                }
            }
        }
        with self.assertRaises(ImportFailure) as ctx:
            extract_records(five)
        self.assertEqual(ctx.exception.code, "depth_exceeded")

    def test_depth_limit_can_be_tightened(self) -> None:
        value = {"data": {"accounts": {"items": [{"access_token": _token(1)}]}}}
        with self.assertRaises(ImportFailure) as ctx:
            extract_records(value, ImportLimits(max_depth=2))
        self.assertEqual(ctx.exception.code, "depth_exceeded")

    def test_candidate_limit_is_hard_and_exact_boundary_allowed(self) -> None:
        records = [{"access_token": _token(i)} for i in range(3)]
        with self.assertRaises(ImportFailure) as ctx:
            extract_records(records, ImportLimits(max_candidates=2))
        self.assertEqual(ctx.exception.code, "candidate_limit_exceeded")

        exact = extract_records(records[:2], ImportLimits(max_candidates=2))
        self.assertEqual(len(exact.records), 2)

    def test_structural_paths_and_raw_repr_hide_values(self) -> None:
        token = _token(7)
        result = extract_records({"items": [{"access_token": token}]})
        record = result.records[0]
        self.assertIsInstance(record, RawRecord)
        self.assertEqual(record.path, "$.items[0]")
        self.assertNotIn(token, repr(record))
        self.assertNotIn(token, repr(result))


if __name__ == "__main__":
    unittest.main()
