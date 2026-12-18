"""Lossless splitting and atomic publication of a complete digest."""
from dataclasses import replace


def split_notice(notice, limit=1024):
    remaining = notice.body
    bodies = []
    while len(remaining) > limit:
        # Keep newline/IPO separators with the preceding part so concatenation
        # exactly recovers the original text, even for unusually long names.
        end = max(remaining.rfind("\n", 0, limit), remaining.rfind("，", 0, limit)) + 1
        end = end or limit
        bodies.append(remaining[:end])
        remaining = remaining[end:]
    bodies.append(remaining)
    if len(bodies) == 1:
        return (notice,)
    return tuple(replace(notice,
                         event_id=notice.event_id if index == 0 else f"{notice.event_id}:{index + 1:06d}",
                         title=f"{notice.title} ({index + 1}/{len(bodies)})", body=body,
                         attachment_path=notice.attachment_path if index == 0 else None)
                 for index, body in enumerate(bodies))


def publish(service, notice):
    parts = split_notice(notice)
    if len(parts) == 1:
        return service.publish(notice)
    return service.publish(parts[0], related=parts[1:])


def rows(store, event_id):
    with store.connection() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM deliveries WHERE event_id=? OR event_id LIKE ? ORDER BY event_id,channel",
            (event_id, event_id + ":%"))]
