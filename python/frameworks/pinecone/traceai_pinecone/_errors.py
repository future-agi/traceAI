"""The status text of a failed span."""

from opentelemetry.trace import Span, Status, StatusCode


def set_error_status(span: Span, error: BaseException) -> None:
    """Fail the span with the text ``<class>: <message>``.

    FITracer would cut the class name. The message gets the same redaction here,
    and hidden error details leave out the whole text.
    """
    try:
        message = str(error)
    except Exception:  # noqa: BLE001 - an error without a text still fails the span
        message = ""
    config = getattr(span, "_self_config", None)
    if config is not None:
        message = config.mask("exception.message", message)
    text = None if message is None else f"{type(error).__name__}: {message}"
    getattr(span, "__wrapped__", span).set_status(Status(StatusCode.ERROR, text))
