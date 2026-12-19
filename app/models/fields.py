from typing import Annotated

from pydantic import StringConstraints

NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
NonEmptyStr = Annotated[str, StringConstraints(min_length=1)]

# Sort values travel in cursors capped at 4096 characters, so sortable text has a length cap.
SORTABLE_TEXT_MAX = 300
PERSON_NAME_MAX = 100
EMAIL_MAX = 254
SortableText = Annotated[str, StringConstraints(max_length=SORTABLE_TEXT_MAX)]
NonBlankSortableText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SORTABLE_TEXT_MAX)]
PersonName = Annotated[str, StringConstraints(max_length=PERSON_NAME_MAX)]
NonBlankPersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=PERSON_NAME_MAX)]
Email = Annotated[str, StringConstraints(max_length=EMAIL_MAX)]
