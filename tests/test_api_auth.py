"""app/api/auth：头解析边界、双头一致性、认证桥接脱敏（fake-only）。"""

from __future__ import annotations

import unittest

from app.api import auth

TOKEN = "sk-lite-" + "a" * 32


class FakeService:
    def __init__(self, result: object = None, error: BaseException | None = None) -> None:
        self.seen: list[object] = []
        self._result = result if result is not None else {"ok": True}
        self._error = error

    def verify(self, presented: object) -> object:
        self.seen.append(presented)
        if self._error is not None:
            raise self._error
        return self._result


class DuplicateVerifyService:
    def verify(self, presented: object) -> object:
        raise AssertionError("must not be called")


# 恶意鸭子类型 headers 的探针文本：任何折叠后的错误都不得包含它。
LEAK = "leak-" + "b" * 8


class ExplodingIterable:
    """``__iter__`` 立刻抛异常（仍满足 ``isinstance(..., Iterable)``）。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def __iter__(self):  # noqa: ANN204 - 故意不返回迭代器
        raise self._error


class ExplodingIterator(ExplodingIterable):
    """``__iter__`` 返回自身，首个 ``__next__`` 抛异常（解析中途失败）。"""

    def __iter__(self):  # noqa: ANN204
        return self

    def __next__(self):  # noqa: ANN204
        raise self._error


class ExplodingLenPair(tuple):
    """tuple 子类：``len(pair)`` 抛异常（绕过 tuple 快路径）。"""

    def __len__(self) -> int:
        raise RuntimeError(LEAK)


class ExplodingIterPair(tuple):
    """tuple 子类：``len()`` 正常但 ``name, value = pair`` 解包抛异常。"""

    def __iter__(self):  # noqa: ANN204
        raise RuntimeError(LEAK)


class ExplodingLenHeaders:
    """``__len__`` 抛异常、``__iter__`` 合法：不得因此泄露或崩溃。"""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        self._pairs = pairs

    def __len__(self) -> int:
        raise RuntimeError(LEAK)

    def __iter__(self):  # noqa: ANN204
        return iter(self._pairs)


class ParseCredentialTests(unittest.TestCase):
    def test_bearer_header_is_parsed(self) -> None:
        credential = auth.parse_credential([("Authorization", f"Bearer {TOKEN}")])
        self.assertEqual(credential.token, TOKEN)

    def test_header_names_are_case_insensitive(self) -> None:
        for name in ("authorization", "AUTHORIZATION", "AuThOrIzAtIoN"):
            with self.subTest(name=name):
                self.assertEqual(
                    auth.parse_credential([(name, f"bearer {TOKEN}")]).token, TOKEN
                )
        for name in ("x-api-key", "X-Api-Key", "X-API-KEY"):
            with self.subTest(name=name):
                self.assertEqual(auth.parse_credential([(name, TOKEN)]).token, TOKEN)

    def test_bearer_scheme_is_case_insensitive(self) -> None:
        self.assertEqual(
            auth.parse_credential([("authorization", f"BeArEr {TOKEN}")]).token, TOKEN
        )

    def test_two_headers_with_same_token_are_allowed(self) -> None:
        credential = auth.parse_credential(
            [("authorization", f"Bearer {TOKEN}"), ("x-api-key", TOKEN)]
        )
        self.assertEqual(credential.token, TOKEN)

    def test_two_headers_with_different_tokens_are_rejected(self) -> None:
        with self.assertRaises(auth.AuthError):
            auth.parse_credential(
                [("authorization", f"Bearer {TOKEN}"), ("x-api-key", TOKEN + "b")]
            )

    def test_identical_duplicates_are_allowed(self) -> None:
        self.assertEqual(
            auth.parse_credential(
                [("authorization", f"Bearer {TOKEN}"), ("authorization", f"Bearer {TOKEN}")]
            ).token,
            TOKEN,
        )
        self.assertEqual(
            auth.parse_credential([("x-api-key", TOKEN), ("x-api-key", TOKEN)]).token,
            TOKEN,
        )

    def test_conflicting_duplicates_are_rejected(self) -> None:
        with self.assertRaises(auth.AuthError):
            auth.parse_credential(
                [("authorization", f"Bearer {TOKEN}"), ("Authorization", f"Bearer {TOKEN}x")]
            )
        with self.assertRaises(auth.AuthError):
            auth.parse_credential([("x-api-key", TOKEN), ("X-Api-Key", TOKEN + "x")])

    def test_unrelated_headers_are_ignored(self) -> None:
        credential = auth.parse_credential(
            [
                ("Accept", "application/json"),
                ("x-api-key", TOKEN),
                ("user-agent", "test"),
            ]
        )
        self.assertEqual(credential.token, TOKEN)

    def test_missing_credentials_are_rejected(self) -> None:
        for headers in ([], [("Accept", "application/json")]):
            with self.subTest(headers=headers):
                with self.assertRaises(auth.AuthError):
                    auth.parse_credential(headers)

    def test_malformed_authorization_is_rejected(self) -> None:
        bad_values = (
            "",
            "Bearer",
            "Bearer ",
            "Bearer  " + TOKEN,
            "Bearer\t" + TOKEN,
            "Bearer " + TOKEN + " extra",
            " " + f"Bearer {TOKEN}",
            f"Bearer{TOKEN}",
            f"Basic {TOKEN}",
            f"Bearer {TOKEN}\x00",
            f"Bearer {TOKEN[:-1]}\x1f",
            f"Bearer {TOKEN}é",
        )
        for value in bad_values:
            with self.subTest(value=value):
                with self.assertRaises(auth.AuthError):
                    auth.parse_credential([("authorization", value)])

    def test_empty_or_whitespace_api_key_is_rejected(self) -> None:
        for value in ("", " ", TOKEN + " ", " " + TOKEN, TOKEN + "\x7f"):
            with self.subTest(value=value):
                with self.assertRaises(auth.AuthError):
                    auth.parse_credential([("x-api-key", value)])

    def test_oversized_credential_is_rejected(self) -> None:
        oversized = "a" * (auth.MAX_CREDENTIAL_BYTES + 1)
        for headers in ([("x-api-key", oversized)], [("authorization", f"Bearer {oversized}")]):
            with self.subTest(headers=headers):
                with self.assertRaises(auth.AuthError):
                    auth.parse_credential(headers)

    def test_malformed_header_containers_are_rejected(self) -> None:
        bad_inputs = (
            None,
            "authorization: bearer x",
            b"authorization",
            {"authorization": f"Bearer {TOKEN}"},
            [("authorization", f"Bearer {TOKEN}", "extra")],
            [("authorization",)],
            ["ab"],
            [(b"authorization", f"Bearer {TOKEN}")],
            [("authorization", b"Bearer x")],
            [("authorization", f"Bearer {TOKEN}\n")],
            [("author(i)zation", f"Bearer {TOKEN}")],
            [("authorization ", f"Bearer {TOKEN}")],
            [None],
            7,
        )
        for headers in bad_inputs:
            with self.subTest(headers=repr(headers)):
                with self.assertRaises(auth.AuthError):
                    auth.parse_credential(headers)

    def test_credential_repr_hides_token(self) -> None:
        credential = auth.parse_credential([("x-api-key", TOKEN)])
        self.assertNotIn(TOKEN, repr(credential))
        self.assertEqual(repr(credential), "PresentedCredential(token=<hidden>)")


class HostileHeadersTests(unittest.TestCase):
    """恶意鸭子类型 headers：普通异常一律折叠成固定 AuthError，不泄露。"""

    def _assert_folded(self, caught) -> None:  # noqa: ANN001 - unittest 上下文
        raised = caught.exception
        self.assertIs(type(raised), auth.AuthError)
        self.assertEqual(raised.code, "authentication_failed")
        self.assertEqual(str(raised), "authentication_failed")
        self.assertEqual(repr(raised), "AuthError(code='authentication_failed')")
        self.assertEqual(raised.args, ("authentication_failed",))
        self.assertNotIn(LEAK, str(raised) + repr(raised) + repr(raised.args))
        self.assertIsNone(raised.__cause__)
        self.assertTrue(raised.__suppress_context__)

    def _hostile_inputs(self) -> tuple[object, ...]:
        def exploding_generator():  # type: ignore[no-untyped-def]
            yield ("x-api-key", TOKEN)
            raise RuntimeError(LEAK)

        class NonIterableResult:
            def __iter__(self):  # noqa: ANN204
                return 7

        return (
            ExplodingIterable(RuntimeError(LEAK)),
            ExplodingIterator(RuntimeError(LEAK)),
            ExplodingIterator(ValueError(TOKEN)),
            ExplodingIterable(TypeError(LEAK)),
            ExplodingIterable(IndexError(LEAK)),
            [("x-api-key", TOKEN), ExplodingLenPair(("x", TOKEN))],
            [ExplodingIterPair(("authorization", f"Bearer {TOKEN}"))],
            [("x-api-key", TOKEN), ExplodingIterPair(("a", "b"))],
            exploding_generator(),
            NonIterableResult(),
        )

    def test_hostile_iterables_fold_to_fixed_auth_error(self) -> None:
        for headers in self._hostile_inputs():
            with self.subTest(headers=type(headers).__name__):
                with self.assertRaises(auth.AuthError) as caught:
                    auth.parse_credential(headers)
                self._assert_folded(caught)

    def test_hostile_headers_never_reach_service(self) -> None:
        service = DuplicateVerifyService()
        for headers in self._hostile_inputs():
            with self.subTest(headers=type(headers).__name__):
                with self.assertRaises(auth.AuthError) as caught:
                    auth.authenticate(headers, service)
                self._assert_folded(caught)

    def test_exploding_len_on_headers_does_not_leak(self) -> None:
        # ``__len__`` 未被使用，因此合法 iter 仍解析成功；关键是不得崩溃或泄露。
        headers = ExplodingLenHeaders([("x-api-key", TOKEN)])
        try:
            credential = auth.parse_credential(headers)
        except auth.AuthError as error:
            self.assertEqual(error.code, "authentication_failed")
            self.assertNotIn(LEAK, str(error) + repr(error))
        else:
            self.assertEqual(credential.token, TOKEN)

    def test_base_exceptions_are_not_swallowed(self) -> None:
        for error in (KeyboardInterrupt(), SystemExit(0), GeneratorExit()):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)):
                    auth.parse_credential(ExplodingIterable(error))

    def test_legitimate_and_existing_reject_paths_are_unchanged(self) -> None:
        self.assertEqual(auth.parse_credential([("x-api-key", TOKEN)]).token, TOKEN)
        self.assertEqual(
            auth.parse_credential([("authorization", f"Bearer {TOKEN}")]).token, TOKEN
        )
        # 已有 AuthError 路径：code/repr 不变，且不重新包装（保持原有 raise）。
        with self.assertRaises(auth.AuthError) as caught:
            auth.parse_credential([("authorization", "Basic x")])
        raised = caught.exception
        self.assertIs(type(raised), auth.AuthError)
        self.assertEqual(raised.code, "authentication_failed")
        self.assertEqual(repr(raised), "AuthError(code='authentication_failed')")
        self.assertIsNone(raised.__cause__)


class PresentedCredentialTests(unittest.TestCase):
    def test_valid_token_can_be_constructed_directly(self) -> None:
        credential = auth.PresentedCredential(TOKEN)
        self.assertEqual(credential.token, TOKEN)
        self.assertEqual(repr(credential), "PresentedCredential(token=<hidden>)")
        self.assertNotIn(TOKEN, repr(credential) + str(credential))

    def test_invalid_tokens_are_rejected_like_parse(self) -> None:
        oversized = "a" * (auth.MAX_CREDENTIAL_BYTES + 1)
        bad_tokens = (
            "",
            " ",
            TOKEN + " ",
            " " + TOKEN,
            TOKEN + "\x00",
            TOKEN + "\x1f",
            TOKEN + "\x7f",
            TOKEN + "\n",
            "bearer " + TOKEN,
            TOKEN + "\u00e9",
            oversized,
        )
        for token in bad_tokens:
            with self.subTest(token_repr=repr(token[:16])):
                with self.assertRaises(auth.AuthError) as caught:
                    auth.PresentedCredential(token)
                raised = caught.exception
                self.assertEqual(raised.code, "authentication_failed")
                self.assertEqual(str(raised), "authentication_failed")
                self.assertEqual(
                    repr(raised), "AuthError(code='authentication_failed')"
                )
                self.assertIsNone(raised.__cause__)
                if token:
                    self.assertNotIn(token[:16], str(raised) + repr(raised))

    def test_non_string_token_is_rejected(self) -> None:
        for value in (None, b"a" * 32, 7, [TOKEN], bytearray(b"x")):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(auth.AuthError):
                    auth.PresentedCredential(value)  # type: ignore[arg-type]

    def test_max_length_boundary_matches_parse(self) -> None:
        exact = "a" * auth.MAX_CREDENTIAL_BYTES
        self.assertEqual(auth.PresentedCredential(exact).token, exact)
        self.assertEqual(
            auth.parse_credential([("x-api-key", exact)]).token, exact
        )
        with self.assertRaises(auth.AuthError):
            auth.PresentedCredential(exact + "a")


class AuthenticateTests(unittest.TestCase):
    def test_calls_verify_with_raw_token(self) -> None:
        service = FakeService(result="view")
        result = auth.authenticate([("x-api-key", TOKEN)], service)
        self.assertEqual(result, "view")
        self.assertEqual(service.seen, [TOKEN])

    def test_any_service_error_becomes_fixed_auth_error(self) -> None:
        errors_to_raise = (
            RuntimeError("boom " + TOKEN),
            ValueError(TOKEN),
            LookupError(),
            Exception("leak"),
        )
        for error in errors_to_raise:
            with self.subTest(error=type(error).__name__):
                service = FakeService(error=error)
                with self.assertRaises(auth.AuthError) as caught:
                    auth.authenticate([("x-api-key", TOKEN)], service)
                raised = caught.exception
                self.assertEqual(raised.code, "authentication_failed")
                self.assertEqual(str(raised), "authentication_failed")
                self.assertEqual(repr(raised), "AuthError(code='authentication_failed')")
                self.assertNotIn(TOKEN, str(raised) + repr(raised))
                self.assertIsNone(raised.__cause__)
                self.assertTrue(raised.__suppress_context__)

    def test_service_without_verify_is_rejected(self) -> None:
        for service in (object(), None, type("S", (), {"verify": 1})()):
            with self.subTest(service=service):
                with self.assertRaises(auth.AuthError):
                    auth.authenticate([("x-api-key", TOKEN)], service)

    def test_bad_headers_never_reach_service(self) -> None:
        service = DuplicateVerifyService()
        with self.assertRaises(auth.AuthError):
            auth.authenticate([("authorization", "Bearer nope nope")], service)

    def test_service_exception_is_not_reraised(self) -> None:
        service = FakeService(error=RuntimeError(TOKEN))
        try:
            auth.authenticate([("x-api-key", TOKEN)], service)
        except auth.AuthError:
            pass
        else:  # pragma: no cover
            self.fail("expected AuthError")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
