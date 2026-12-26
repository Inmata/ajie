"""Compare only positively observed local edges on this page, never model intent."""


def projections(rows):
    groups = {}
    result = []
    for row in rows:
        stage = row["kind"]
        if stage not in {"public.authorized", "public.project", "public.invoke"}:
            continue
        projection = row["subject"] if stage == "public.project" else row["parent"]
        link = row["fields"].get("link_ref")
        key = row["run"], row["scope"], row["root"], projection, link
        groups.setdefault(key, {}).setdefault(stage, []).append(row)
    for (_, scope, _, projection, link), group in groups.items():
        requested = group.get("public.authorized", [])
        projected = group.get("public.project", [])
        # A budget-only projection may have no client call. This is not proof
        # of skipping or suppression; only report a comparison for a client edge.
        for call in group.get("public.invoke", ()):
            assessment = dict(projection=projection, client_event=call["event_id"],
                              comparison="unknown", boundary="local_client_call")
            if (projection and link and scope and len(requested) == len(projected) == 1):
                a, b, c = (r["fields"].get("target_ref") for r in (requested[0], projected[0], call))
                assessment["authorized_event"] = requested[0]["event_id"]
                assessment["project_event"] = projected[0]["event_id"]
                if a and b and c:
                    assessment["comparison"] = ("authorized_to_project" if a != b else
                                                "project_to_client" if b != c else "observed_same")
            result.append(assessment)
    return result
