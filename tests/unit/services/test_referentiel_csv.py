"""Unit tests for the chunked reading of the reference datasets' CSV files."""

import pytest

from app.exceptions.referentiel import ReferentielSyncSourceError
from app.services import referentiel_csv
from app.services.referentiel_csv import MAX_LINE_BYTES, iter_lines


class TestIterLines:
    def test_a_line_split_across_two_chunks_is_joined(self):
        """GIVEN a line cut between two chunks of the stream
        WHEN the stream is split into lines
        THEN the two halves come back as one line."""
        lines = list(iter_lines([b"cle_interop;numero\n75056_", b"0001;12\n"]))

        assert lines == [b"cle_interop;numero", b"75056_0001;12"]

    def test_the_carriage_return_of_a_crlf_line_is_dropped(self):
        """GIVEN a file whose lines end with a CRLF
        WHEN it is split into lines
        THEN the carriage return is not part of the line."""
        assert list(iter_lines([b"a;b\r\nc;d\r\n"])) == [b"a;b", b"c;d"]

    def test_a_last_line_without_a_newline_is_yielded(self):
        """GIVEN a stream that ends without a newline
        WHEN it is split into lines
        THEN the last line is still yielded: the end of the stream ends it."""
        assert list(iter_lines([b"a;b\n", b"c;d"])) == [b"a;b", b"c;d"]

    def test_a_line_that_grows_past_the_cap_is_refused(self):
        """GIVEN a stream that never ends its line
        WHEN more than ``MAX_LINE_BYTES`` are read without a newline
        THEN the source is refused instead of buffering the whole file."""
        blocks = [b"x" * MAX_LINE_BYTES, b"x" * 1]

        with pytest.raises(ReferentielSyncSourceError, match="longer than"):
            list(iter_lines(blocks))

    def test_a_terminated_line_over_the_cap_is_refused(self):
        """GIVEN one chunk holding a whole line beyond the cap, newline
        included — a decompressor hands over blocks of its own size
        WHEN it is split into lines
        THEN the line is refused like one that arrives in pieces."""
        blocks = [b"x" * (MAX_LINE_BYTES + 1) + b"\n"]

        with pytest.raises(ReferentielSyncSourceError, match="longer than"):
            list(iter_lines(blocks))

    def test_a_line_exactly_at_the_cap_is_read(self):
        """GIVEN a line of exactly ``MAX_LINE_BYTES``
        WHEN the stream is split into lines
        THEN it is read: the cap is a ceiling, not a limit on the last line."""
        line = b"x" * MAX_LINE_BYTES

        assert list(iter_lines([line, b"\n"])) == [line]
        assert list(iter_lines([line + b"\n"])) == [line]

    def test_the_cap_is_read_from_the_module(self, monkeypatch):
        """GIVEN a cap reduced for the test
        WHEN a line grows past it
        THEN the refusal comes from the byte count, not from the chunk size."""
        monkeypatch.setattr(referentiel_csv, "MAX_LINE_BYTES", 8)

        with pytest.raises(ReferentielSyncSourceError, match="longer than 8 bytes"):
            list(iter_lines([b"1234", b"5678", b"90"]))
