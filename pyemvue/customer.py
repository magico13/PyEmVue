from __future__ import annotations

import datetime
from typing import Any


class Customer(object):
    def __init__(
        self,
        gid: int = 0,
        email: str = "",
        firstName: str = "",
        lastName: str = "",
        createdAt: datetime.datetime = datetime.datetime(1970, 1, 1),
    ) -> None:
        self.customer_gid = gid
        self.email = email
        self.first_name = firstName
        self.last_name = lastName
        self.created_at = createdAt

    def from_json_dictionary(self, js: dict[str, Any]) -> Customer:
        """Populate customer data from a dictionary extracted from the response json."""
        if "customerGid" in js:
            self.customer_gid = js["customerGid"]
        if "email" in js:
            self.email = js["email"]
        if "firstName" in js:
            self.first_name = js["firstName"]
        if "lastName" in js:
            self.last_name = js["lastName"]
        if "createdAt" in js:
            self.created_at = js["createdAt"]
        return self
