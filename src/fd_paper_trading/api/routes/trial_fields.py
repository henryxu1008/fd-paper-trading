"""Field contracts shared by trial invitations and support filters."""
from typing import Annotated

from pydantic import StringConstraints

Batch = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=40,
                                         pattern=r"^[a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿_-]*$")]
