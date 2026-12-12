"""구조화된 오류.

이 서버는 "없는 것을 없다고 말하기"를 가장 중요하게 본다. ``NOT_FOUND``와
``UPSTREAM_ERROR``·``DETAIL_NOT_AVAILABLE``을 구분하지 않으면 원본 서버 장애를
자료 부존재로 잘못 해석해 실재하는 예규를 "없습니다"라고 답할 수 있다.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    #: 조회 조건에 정확히 일치하는 자료가 원본에 없다. 부존재 주장.
    NOT_FOUND = "NOT_FOUND"
    #: 같은 문서번호를 가진 자료가 여러 건이라 하나를 확정할 수 없다.
    AMBIGUOUS_DOCUMENT_NUMBER = "AMBIGUOUS_DOCUMENT_NUMBER"
    #: 후보 검색 한도에 도달해 문서번호의 유일성·부존재를 확정하지 못했다.
    LOOKUP_INCOMPLETE = "LOOKUP_INCOMPLETE"
    #: 문서는 찾았으나 본문을 원본이 제공하지 않는다. 부존재 주장 아님.
    DETAIL_NOT_AVAILABLE = "DETAIL_NOT_AVAILABLE"
    #: 국세법령정보시스템이 오류·점검·비정상 응답을 반환. 부존재 주장 아님.
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    #: 응답 형식이 예상과 달라 파싱하지 못했다 (사이트 구조 변경 신호).
    PARSE_ERROR = "PARSE_ERROR"
    #: 이 서버의 자체 요청 한도에 걸렸다.
    RATE_LIMITED = "RATE_LIMITED"
    #: 입력이 잘못됐다.
    INVALID_INPUT = "INVALID_INPUT"
    #: 시간 초과.
    TIMEOUT = "TIMEOUT"


#: 모델이 확인하지 않은 본문이나 결론을 만들지 않도록 붙이는 지시문.
GUARDRAIL: dict[ErrorCode, str] = {
    ErrorCode.NOT_FOUND: (
        "원본에 일치하는 자료가 없습니다. 문서 내용을 추측하거나 생성하지 마세요. "
        "비슷한 문서를 정답으로 제시하지 말고, 사용자에게 '조회 실패'를 그대로 보고하세요."
    ),
    ErrorCode.AMBIGUOUS_DOCUMENT_NUMBER: (
        "동일한 문서번호를 가진 자료가 여러 건입니다. 임의로 하나를 정답으로 선택하지 말고 "
        "문서 주제나 검색 결과의 ntstDcmId로 대상을 구분하세요."
    ),
    ErrorCode.LOOKUP_INCOMPLETE: (
        "문서번호 후보를 끝까지 확인하지 못했습니다. 한 문서를 정답으로 선택하거나 "
        "자료가 없다고 단정하지 말고, 검색 결과의 ntstDcmId로 대상을 지정하세요."
    ),
    ErrorCode.DETAIL_NOT_AVAILABLE: (
        "문서는 존재하지만 본문을 가져오지 못했습니다. 본문을 추측·생성하지 마세요. "
        "메타데이터와 원문 링크만 제시하고, 본문은 확인하지 못했음을 명시하세요."
    ),
    ErrorCode.UPSTREAM_ERROR: (
        "국세법령정보시스템 응답 실패입니다. 이는 '자료가 없다'는 뜻이 아닙니다. "
        "자료 부존재로 단정하지 말고 일시적 조회 실패로 보고하세요."
    ),
    ErrorCode.PARSE_ERROR: "원본 응답을 해석하지 못했습니다. 내용을 추측하지 말고 조회 실패로 보고하세요.",
    ErrorCode.RATE_LIMITED: "요청 한도에 걸렸습니다. 잠시 후 재시도하세요. 자료 부존재가 아닙니다.",
    ErrorCode.INVALID_INPUT: "입력이 잘못되었습니다. 결과를 추측하지 마세요.",
    ErrorCode.TIMEOUT: "시간 초과입니다. 자료 부존재가 아닙니다.",
}


class NtsError(Exception):
    """국세법령정보시스템 조회 오류."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        hints: list[str] | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hints = hints or []
        self.detail = detail

    def envelope(self) -> dict[str, Any]:
        """LLM 이 읽을 오류 봉투."""
        error: dict[str, Any] = {"code": str(self.code), "message": self.message}
        if self.hints:
            error["hints"] = self.hints
        if self.detail:
            error["detail"] = self.detail
        guardrail = GUARDRAIL[self.code]
        if self.code == ErrorCode.NOT_FOUND and self.detail and self.detail.get("total") and "page" in self.detail:
            guardrail = "검색 결과가 있습니다. 전체 건수와 페이지 크기를 확인해 범위 안의 페이지를 요청하세요."
        return {"ok": False, "error": error, "guardrail": guardrail}


def not_found(message: str, hints: list[str] | None = None, **detail: Any) -> NtsError:
    return NtsError(ErrorCode.NOT_FOUND, message, hints=hints, detail=detail or None)


def upstream(message: str, **detail: Any) -> NtsError:
    return NtsError(ErrorCode.UPSTREAM_ERROR, message, detail=detail or None)
