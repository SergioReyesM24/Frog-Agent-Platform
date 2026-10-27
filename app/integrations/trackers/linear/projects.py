"""Read the Linear team's and project's display names without exposing tokens."""

import httpx


def discover_projects(
    endpoint: str, token: str, auth_scheme: str
) -> dict[str, list[dict[str, str]]]:
    result = {}
    with httpx.Client(timeout=12) as client:
        for resource in ("teams", "projects"):
            items: list[dict[str, str]] = []
            cursor = None
            seen = set()
            # Separate connections keep each cursor tied to its own collection.
            for _ in range(100):
                response = client.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {token}"
                        if auth_scheme == "bearer"
                        else token
                    },
                    json={
                        "query": f"query FrogSetup($after: String) {{ {resource}(first: 100, after: $after) {{ nodes {{ id name }} pageInfo {{ hasNextPage endCursor }} }} }}",
                        "variables": {"after": cursor},
                    },
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise TypeError("Linear returned an invalid response")
                if payload.get("errors"):
                    raise ValueError("Linear rejected the project query")
                connection = payload.get("data", {}).get(resource, {})
                nodes = connection.get("nodes")
                if not isinstance(nodes, list) or any(
                    not isinstance(item, dict)
                    or not isinstance(item.get("id"), str)
                    or not isinstance(item.get("name"), str)
                    for item in nodes
                ):
                    raise ValueError("Linear returned an invalid project list")
                items.extend({"id": item["id"], "name": item["name"]} for item in nodes)
                page = connection.get("pageInfo", {})
                if not page.get("hasNextPage"):
                    break
                cursor = page.get("endCursor")
                if not isinstance(cursor, str) or not cursor or cursor in seen:
                    raise ValueError("Linear returned an invalid pagination cursor")
                seen.add(cursor)
            else:
                raise ValueError(
                    "Linear project catalog exceeds 100 pages; narrow token access"
                )
            result[resource] = items
    return result
