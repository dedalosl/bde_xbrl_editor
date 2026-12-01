"""Reuse the original XML spelling of unchanged top-level elements."""

import re
from dataclasses import dataclass
from xml.parsers.expat import ExpatError, ParserCreate

from lxml import etree

_START_TAG = re.compile(rb"""<(?:[^<>"']|"[^"]*"|'[^']*')*>""")


@dataclass(frozen=True)
class _ElementSpan:
    start: int
    content_start: int
    content_end: int
    end: int


@dataclass(frozen=True)
class _DocumentSpans:
    body_start: int
    body_end: int
    elements: list[_ElementSpan]

    def gaps(self, xml: bytes) -> list[bytes]:
        starts = [span.start for span in self.elements] + [self.body_end]
        ends = [self.body_start] + [span.end for span in self.elements]
        return [xml[end:start] for end, start in zip(ends, starts, strict=True)]


def _document_spans(xml: bytes) -> _DocumentSpans:
    parser = ParserCreate()
    depth = 0
    body_start = body_end = start = opening_end = 0
    elements: list[_ElementSpan] = []

    def start_element(_name: str, _attributes: dict[str, str]) -> None:
        nonlocal depth, body_start, start, opening_end
        if depth <= 1:
            offset = parser.CurrentByteIndex
            match = _START_TAG.match(xml, offset)
            if match is None:
                raise ValueError("XML element has no source start tag")
            if depth == 0:
                body_start = match.end()
            else:
                start, opening_end = offset, match.end()
        depth += 1

    def end_element(_name: str) -> None:
        nonlocal depth, body_end
        depth -= 1
        if depth == 0:
            body_end = parser.CurrentByteIndex
        elif depth == 1:
            if xml[opening_end - 2 : opening_end] == b"/>":
                elements.append(_ElementSpan(start, opening_end, opening_end, opening_end))
            else:
                close = parser.CurrentByteIndex
                elements.append(_ElementSpan(start, opening_end, close, xml.index(b">", close) + 1))

    parser.StartElementHandler = start_element
    parser.EndElementHandler = end_element
    parser.Parse(xml, True)
    if body_start > body_end or xml[body_start - 2 : body_start] == b"/>":
        raise ValueError("XML has no original root content to update")
    return _DocumentSpans(body_start, body_end, elements)


def _update_element(
    source: bytes,
    before: bytes,
    after: bytes,
    raw: _ElementSpan,
    old: _ElementSpan,
    new: _ElementSpan,
    newline: bytes,
) -> bytes:
    if before[old.start : old.end] == after[new.start : new.end]:
        return source[raw.start : raw.end]

    # A scalar edit can retain the original start and end tags, including
    # attribute quoting and spacing that lxml normalizes when serializing.
    new_content = after[new.content_start : new.content_end]
    if (
        raw.content_end < raw.end
        and b"<" not in before[old.content_start : old.content_end]
        and b"<" not in new_content
        and before[old.start : old.content_start] == after[new.start : new.content_start]
        and before[old.content_end : old.end] == after[new.content_end : new.end]
    ):
        return (
            source[raw.start : raw.content_start]
            + new_content.replace(b"\n", newline)
            + source[raw.content_end : raw.end]
        )
    return after[new.start : new.end].replace(b"\n", newline)


def preserve_source_spelling(
    source: bytes,
    before: bytes,
    after: bytes,
    old_elements: list[etree._Element],
    new_elements: list[etree._Element],
    *,
    encoding: str,
) -> bytes:
    """Keep the original prolog, root tags and unchanged child elements."""
    if before == after:
        return source
    if encoding.lower() not in {"utf-8", "utf8", "ascii", "us-ascii"} or b"<!DOCTYPE" in source:
        return after
    try:
        raw, old, new = [_document_spans(xml) for xml in (source, before, after)]
    except (ExpatError, ValueError):
        return after
    if len(raw.elements) != len(old.elements) or len(old.elements) != len(old_elements):
        return after
    if len(new.elements) != len(new_elements):
        return after
    originals = dict(zip(old_elements, zip(raw.elements, old.elements, strict=True), strict=True))
    # A gap can contain comments, processing instructions and whitespace. Keep
    # its original bytes when neither adjacent element nor the gap has changed.
    original_gaps = dict(
        zip(
            zip([None, *old_elements], [*old_elements, None], strict=True),
            zip(raw.gaps(source), old.gaps(before), strict=True),
            strict=True,
        )
    )
    newline = b"\r\n" if b"\r\n" in source and b"\n" not in source.replace(b"\r\n", b"") else b"\n"
    pieces = [source[: raw.body_start]]
    gaps = new.gaps(after)
    for index, (previous, element, gap) in enumerate(
        zip([None, *new_elements], [*new_elements, None], gaps, strict=True)
    ):
        original_gap = original_gaps.get((previous, element))
        if original_gap is not None and original_gap[1] == gap:
            pieces.append(original_gap[0])
        else:
            pieces.append(gap.replace(b"\n", newline))
        if element is None:
            break
        span = new.elements[index]
        original = originals.get(element)
        if original is not None:
            pieces.append(_update_element(source, before, after, *original, span, newline))
        else:
            pieces.append(after[span.start : span.end].replace(b"\n", newline))
    pieces.append(source[raw.body_end :])
    return b"".join(pieces)
