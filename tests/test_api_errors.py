"""app/api/errors：固定错误码/状态码/错误体与安全回退。"""

from __future__ import annotations

import inspect
import unittest

from app.api import errors


class ErrorCodeTableTests(unittest.TestCase):
    def test_codes_are_exactly_the_frozen_set(self) -> None:
        self.assertEqual(
            errors.ERROR_CODES,
            frozenset(
                {
                    "authentication_failed",
                    "invalid_request",
                    "invalid_prompt",
                    "invalid_model",
                    "invalid_n",
                    "invalid_size",
                    "invalid_quality",
                    "invalid_image",
                    "invalid_mask",
                    "edit_unsupported",
                    "n_exceeds_model_limit",
                    "size_unsupported",
                    "stream_unsupported",
                    "model_not_found",
                    "response_format_unsupported",
                    "queue_full",
                    "not_implemented",
                    "upstream_not_configured",
                    "upstream_error",
                    "upstream_timeout",
                    "upstream_bad_request",
                    "upstream_auth_failed",
                    "no_available_account",
                    "no_image_generated",
                    "content_policy_violation",
                    "insufficient_quota",
                    "media_storage_full",
                    "media_storage_failed",
                    "task_not_found",
                    "internal_error",
                    "payload_too_large",
                }
            ),
        )

    def test_fixed_status_mapping(self) -> None:
        expected = {
            "authentication_failed": 401,
            "invalid_request": 400,
            "invalid_prompt": 400,
            "invalid_model": 400,
            "invalid_n": 400,
            "invalid_size": 400,
            "invalid_quality": 400,
            "invalid_image": 400,
            "invalid_mask": 400,
            "edit_unsupported": 400,
            "n_exceeds_model_limit": 400,
            "size_unsupported": 400,
            "stream_unsupported": 400,
            "model_not_found": 400,
            "response_format_unsupported": 400,
            "queue_full": 429,
            "not_implemented": 501,
            "upstream_not_configured": 503,
            "upstream_error": 502,
            "upstream_timeout": 504,
            "upstream_bad_request": 400,
            "upstream_auth_failed": 502,
            "no_available_account": 503,
            "no_image_generated": 502,
            "content_policy_violation": 400,
            "insufficient_quota": 429,
            "media_storage_full": 507,
            "media_storage_failed": 500,
            "task_not_found": 404,
            "internal_error": 500,
            "payload_too_large": 413,
        }
        self.assertEqual(
            {code: errors.error_spec(code).status for code in expected}, expected
        )

    def test_types_are_fixed_per_family(self) -> None:
        self.assertEqual(
            errors.error_spec("authentication_failed").error_type,
            "authentication_error",
        )
        for code in (
            "invalid_request",
            "invalid_prompt",
            "invalid_model",
            "invalid_n",
            "invalid_size",
            "invalid_quality",
            "invalid_image",
            "invalid_mask",
            "edit_unsupported",
            "n_exceeds_model_limit",
            "size_unsupported",
            "stream_unsupported",
            "model_not_found",
            "response_format_unsupported",
            "queue_full",
            "upstream_bad_request",
            "content_policy_violation",
            "insufficient_quota",
            "task_not_found",
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    errors.error_spec(code).error_type, "invalid_request_error"
                )
        for code in (
            "not_implemented",
            "upstream_not_configured",
            "upstream_error",
            "upstream_timeout",
            "upstream_auth_failed",
            "no_available_account",
            "no_image_generated",
            "media_storage_full",
            "media_storage_failed",
            "internal_error",
        ):
            with self.subTest(code=code):
                self.assertEqual(errors.error_spec(code).error_type, "server_error")

    def test_only_backpressure_codes_carry_retry_after(self) -> None:
        self.assertEqual(
            errors.RETRY_AFTER_CODES, frozenset({"queue_full", "insufficient_quota"})
        )
        self.assertEqual(errors.DEFAULT_RETRY_AFTER_SECONDS, 1)
        self.assertEqual(errors.MIN_RETRY_AFTER_SECONDS, 1)
        self.assertEqual(errors.MAX_RETRY_AFTER_SECONDS, 3600)
        self.assertEqual(errors.retry_after_seconds("queue_full"), 1)
        self.assertEqual(
            errors.retry_after_seconds("insufficient_quota", retry_after=30), 30
        )
        for code in errors.ERROR_CODES - {"queue_full", "insufficient_quota"}:
            with self.subTest(code=code):
                self.assertIsNone(errors.retry_after_seconds(code))

    def test_queue_full_accepts_safe_retry_after_override(self) -> None:
        for value in (1, 3, 60, 3600):
            with self.subTest(value=value):
                spec = errors.error_spec("queue_full", retry_after=value)
                self.assertEqual(spec.retry_after, value)
                self.assertEqual(spec.code, "queue_full")
                self.assertEqual(spec.status, 429)
                self.assertEqual(spec.message, "Queue is full.")
                self.assertEqual(errors.retry_after_seconds("queue_full", retry_after=value), value)
        # 未传时仍为固定默认 1。
        self.assertEqual(errors.error_spec("queue_full").retry_after, 1)
        self.assertEqual(errors.error_spec("queue_full", retry_after=None).retry_after, 1)

    def test_invalid_retry_after_override_falls_back_without_echo(self) -> None:
        for value in (0, -1, 3601, 10**6, True, False, 1.0, "5", [], {}, object()):
            with self.subTest(value_type=type(value).__name__):
                spec = errors.error_spec("queue_full", retry_after=value)
                self.assertEqual(spec.retry_after, errors.DEFAULT_RETRY_AFTER_SECONDS)
                self.assertEqual(spec.message, "Queue is full.")
                self.assertEqual(
                    errors.retry_after_seconds("queue_full", retry_after=value), 1
                )
                text = repr(spec) + str(spec) + repr(errors.error_body("queue_full"))
                for token in ("3601", "1000000", "5", "Traceback"):
                    self.assertNotIn(token, text)

    def test_retry_after_override_is_ignored_for_other_codes(self) -> None:
        for code in errors.ERROR_CODES - {"queue_full", "insufficient_quota"}:
            with self.subTest(code=code):
                self.assertIsNone(
                    errors.error_spec(code, retry_after=5).retry_after
                )
                self.assertIsNone(errors.retry_after_seconds(code, retry_after=5))
        # 未知 code 仍固定回退 internal_error，且不携带 retry_after。
        spec = errors.error_spec("bogus", retry_after=5)
        self.assertEqual(spec.code, "internal_error")
        self.assertEqual(spec.status, 500)
        self.assertIsNone(spec.retry_after)
        self.assertEqual(errors.retry_after_seconds("bogus", retry_after=5), None)
        self.assertEqual(
            errors.error_spec("invalid_result", retry_after=5).code, "internal_error"
        )

    def test_unknown_or_non_string_code_falls_back_to_internal_error(self) -> None:
        for value in ("bogus", "", None, 7, b"invalid_request", object()):
            with self.subTest(value=type(value).__name__):
                spec = errors.error_spec(value)
                self.assertEqual(spec.code, "internal_error")
                self.assertEqual(spec.status, 500)
                self.assertEqual(errors.error_body(value).code, "internal_error")


class ErrorSpecConstructionTests(unittest.TestCase):
    def test_custom_message_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="invalid_request",
                status=400,
                error_type="invalid_request_error",
                message="custom message",
            )

    def test_custom_status_or_type_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="invalid_request",
                status=422,
                error_type="invalid_request_error",
                message="Invalid request.",
            )
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="invalid_request",
                status=400,
                error_type="server_error",
                message="Invalid request.",
            )

    def test_unknown_construction_code_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="custom", status=400, error_type="x", message="y"
            )

    def test_param_is_fixed_and_cannot_be_overridden(self) -> None:
        self.assertEqual(errors.error_spec("model_not_found").param, "model")
        self.assertEqual(errors.error_spec("stream_unsupported").param, "stream")
        self.assertEqual(
            errors.error_spec("response_format_unsupported").param, "response_format"
        )
        self.assertIsNone(errors.error_spec("invalid_request").param)
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="model_not_found",
                status=400,
                error_type="invalid_request_error",
                message="Model not found.",
                param="image",
            )

    def test_retry_after_is_bounded_int_only(self) -> None:
        for value in (1, 2, 60, errors.MAX_RETRY_AFTER_SECONDS):
            with self.subTest(value=value):
                spec = errors.ErrorSpec(
                    code="queue_full",
                    status=429,
                    error_type="invalid_request_error",
                    message="Queue is full.",
                    retry_after=value,
                )
                self.assertEqual(spec.retry_after, value)
        for value in (
            None,
            0,
            -1,
            errors.MAX_RETRY_AFTER_SECONDS + 1,
            True,
            1.0,
            "1",
        ):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ValueError) as caught:
                    errors.ErrorSpec(
                        code="queue_full",
                        status=429,
                        error_type="invalid_request_error",
                        message="Queue is full.",
                        retry_after=value,  # type: ignore[arg-type]
                    )
                message = str(caught.exception)
                self.assertEqual(message, "invalid retry_after")
                self.assertNotIn(str(value), message)
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="invalid_request",
                status=400,
                error_type="invalid_request_error",
                message="Invalid request.",
                retry_after=1,
            )


class ImageContractMappingTests(unittest.TestCase):
    # 显式表：每个客户端可触发的图片契约 code 的固定 param。
    CLIENT_CODES = {
        "invalid_request": None,
        "invalid_prompt": "prompt",
        "invalid_model": "model",
        "invalid_n": "n",
        "stream_unsupported": "stream",
        "response_format_unsupported": "response_format",
        "invalid_size": "size",
        "invalid_quality": "quality",
        "invalid_image": "image",
        "invalid_mask": "mask",
        "model_not_found": "model",
        "edit_unsupported": "model",
        "n_exceeds_model_limit": "n",
        "size_unsupported": "size",
    }

    def test_classification_covers_image_contract_codes(self) -> None:
        from app.images import models

        self.assertEqual(
            errors.IMAGE_CONTRACT_ERROR_CODES,
            frozenset(self.CLIENT_CODES),
        )
        self.assertEqual(errors.IMAGE_RESULT_ERROR_CODES, frozenset({"invalid_result"}))
        self.assertFalse(
            errors.IMAGE_CONTRACT_ERROR_CODES & errors.IMAGE_RESULT_ERROR_CODES
        )
        self.assertEqual(
            errors.IMAGE_CONTRACT_ERROR_CODES | errors.IMAGE_RESULT_ERROR_CODES,
            models.ERROR_CODES,
        )

    def test_client_codes_are_fixed_400_never_internal_error(self) -> None:
        for code, param in self.CLIENT_CODES.items():
            with self.subTest(code=code):
                spec = errors.error_spec(code)
                self.assertEqual(spec.code, code)
                self.assertEqual(spec.status, 400)
                self.assertEqual(spec.error_type, "invalid_request_error")
                self.assertEqual(spec.param, param)
                self.assertIsNone(spec.retry_after)
                self.assertTrue(spec.message)
                self.assertEqual(errors.error_body(code).code, code)
                self.assertEqual(
                    errors.error_body(code).to_dict()["error"]["param"], param
                )

    def test_invalid_result_is_aliased_to_fixed_internal_error(self) -> None:
        spec = errors.error_spec("invalid_result")
        self.assertEqual(spec.code, "internal_error")
        self.assertEqual(spec.status, 500)
        self.assertEqual(spec.error_type, "server_error")
        self.assertEqual(spec.message, "Internal error.")
        self.assertIsNone(spec.param)
        body = errors.error_body("invalid_result").to_dict()
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn("invalid_result", repr(body))
        # 内部码不能被视为可构造的响应规格。
        with self.assertRaises(ValueError):
            errors.ErrorSpec(
                code="invalid_result",
                status=500,
                error_type="server_error",
                message="Internal error.",
            )

    def test_client_codes_reject_custom_message_and_param(self) -> None:
        for code, param in self.CLIENT_CODES.items():
            canonical = errors.error_spec(code)
            with self.subTest(code=code):
                with self.assertRaises(ValueError):
                    errors.ErrorSpec(
                        code=code,
                        status=400,
                        error_type="invalid_request_error",
                        message="echoed input",
                        param=param,
                    )
                with self.assertRaises(ValueError):
                    errors.ErrorSpec(
                        code=code,
                        status=400,
                        error_type="invalid_request_error",
                        message=canonical.message,
                        param="user-supplied",
                    )


class ErrorBodyTests(unittest.TestCase):
    def test_body_has_openai_shape_and_fixed_fields(self) -> None:
        body = errors.error_body("invalid_request").to_dict()
        self.assertEqual(set(body), {"error"})
        self.assertEqual(
            set(body["error"]), {"message", "type", "param", "code"}
        )
        self.assertEqual(body["error"]["code"], "invalid_request")
        self.assertEqual(body["error"]["type"], "invalid_request_error")
        self.assertIsNone(body["error"]["param"])
        self.assertEqual(body["error"]["message"], "Invalid request.")

    def test_body_param_matches_code(self) -> None:
        body = errors.error_body("model_not_found").to_dict()
        self.assertEqual(body["error"]["param"], "model")

    def test_message_is_not_dynamic(self) -> None:
        body_signature = inspect.signature(errors.error_body)
        self.assertEqual(list(body_signature.parameters), ["code"])
        spec_signature = inspect.signature(errors.error_spec)
        self.assertEqual(list(spec_signature.parameters), ["code", "retry_after"])
        retry_parameter = spec_signature.parameters["retry_after"]
        self.assertIs(
            retry_parameter.kind, inspect.Parameter.KEYWORD_ONLY
        )
        self.assertIsNone(retry_parameter.default)
        # 没有任何 **kwargs 通道可以注入动态文本。
        for parameter in spec_signature.parameters.values():
            with self.subTest(parameter=parameter.name):
                self.assertNotIn(
                    parameter.kind,
                    (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.VAR_POSITIONAL),
                )
        self.assertEqual(
            list(inspect.signature(errors.retry_after_seconds).parameters),
            ["code", "retry_after"],
        )
        with self.assertRaises(TypeError):
            errors.error_body("invalid_request", "leak")  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            errors.error_spec("queue_full", 5)  # type: ignore[call-arg]

    def test_repr_does_not_expose_message_or_input(self) -> None:
        spec = errors.error_spec("upstream_not_configured")
        self.assertNotIn("Upstream", repr(spec))
        self.assertIn("upstream_not_configured", repr(spec))
        body = errors.error_body("internal_error")
        self.assertNotIn("Internal", repr(body))
        self.assertEqual(repr(body), "OpenAIErrorBody(code='internal_error')")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
