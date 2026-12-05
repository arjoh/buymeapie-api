"""Create or delete the disposable list used by the live smoke test."""

import json
import re
import sys

from buymeapie_api.storage import Credentials
from buymeapie_api.upstream import ID_PATTERN, BuyMeAPie


def main():
    action, value = sys.argv[1:]
    credentials = Credentials(**json.load(sys.stdin))
    api = BuyMeAPie()
    with api.session(credentials) as client:
        if action == "create":
            response = api.request(
                client,
                "POST",
                "/lists",
                json={
                    "name": value,
                    "items_not_purchased": 0,
                    "items_purchased": 0,
                },
            )
            list_id = str(response.json()["id"])
            if not re.fullmatch(ID_PATTERN, list_id):
                raise ValueError("Unexpected Buy Me a Pie list ID")
            print(list_id)
        elif action == "delete" and re.fullmatch(ID_PATTERN, value):
            api.request(client, "DELETE", f"/lists/{value}")
        else:
            raise ValueError("Expected create <name> or delete <list-id>")


if __name__ == "__main__":
    main()
