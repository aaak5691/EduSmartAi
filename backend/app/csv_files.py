"""CSV downloads that open safely and correctly in a spreadsheet."""

import csv
import io
from collections.abc import Iterable

from fastapi import Response


def _safe(value: object) -> object:
    """Stops a spreadsheet from running a name as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


def csv_response(name: str, header: list[str], rows: Iterable[Iterable[object]]) -> Response:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(header)
    writer.writerows([_safe(value) for value in row] for row in rows)
    return Response(
        # The mark at the start lets Excel read names in every script.
        output.getvalue().encode("utf-8-sig"),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )
