"""HTTP routes for project messages (``tqdaemon.messages``): list and acknowledge."""

from __future__ import annotations

from typing import Any


class MessageRoutes:
    """Mixin for ``Handler``; relies on ``_query``, ``_wconn``, ``_rconn``, ``_json`` and ``_audit``."""

    def _get_messages(self) -> None:
        """GET /api/messages?project=&channel=&since_id=&all=1&attention=1&limit= -> ``{messages, count, last_id}``.

        ``attention=1`` leaves out ``info`` messages.
        """
        from tqdaemon.messages import list_messages

        qs: dict[str, Any] = self._query()  # type: ignore[attr-defined]

        def one(key: str) -> str | None:
            vals = qs.get(key) or [None]
            return vals[0]

        try:
            since = int(one("since_id") or 0)
            limit = int(one("limit") or 100)
        except ValueError:
            self._error("since_id and limit must be integers")  # type: ignore[attr-defined]
            return
        project = one("project")
        if project:
            canon = getattr(self, "_canonical_project", None)  # alias-aware (renamed projects)
            project = canon(project) if canon else project
        items = list_messages(
            self._rconn(),  # type: ignore[attr-defined]
            project=project,
            channel=one("channel"),
            since_id=since,
            include_acked=one("all") in ("1", "true"),
            min_severity="warn" if one("attention") in ("1", "true") else "info",
            limit=limit,
            newest=one("newest") in ("1", "true"),
        )
        self._json({"ok": True, "messages": items, "count": len(items), "last_id": items[-1]["id"] if items else since})  # type: ignore[attr-defined]

    def _post_message_ack(self, raw_id: str) -> None:
        from tqdaemon.messages import ack_message

        mid = self._path_id(raw_id)  # type: ignore[attr-defined]
        if mid is None:
            return
        ok = ack_message(self._wconn(), mid)  # type: ignore[attr-defined]
        if ok:
            self._audit("message_ack", detail=f"message {mid}")  # type: ignore[attr-defined]
        self._json({"ok": ok, "id": mid}, status=200 if ok else 404)  # type: ignore[attr-defined]

    def _post_messages_ack_all(self) -> None:
        """POST /api/messages/ack-all[?project=P] - close every open message (of one project)."""
        self._ack_many(self._project_from_qs(), None)  # type: ignore[attr-defined]

    def _post_messages_ack_kind(self) -> None:
        """POST /api/messages/ack-kind?project=P&kind=K - close every open message of one project and kind."""
        project = self._project_from_qs()  # type: ignore[attr-defined]
        kind = (self._query().get("kind") or [None])[0]  # type: ignore[attr-defined]
        if not project or not kind:
            self._error("project and kind are required")  # type: ignore[attr-defined]
            return
        self._ack_many(project, kind)

    def _ack_many(self, project: str | None, kind: str | None) -> None:
        from tqdaemon.messages import ack_all

        n = ack_all(self._wconn(), project, kind)  # type: ignore[attr-defined]
        if n:
            detail = f"{n} message(s)" + (f" of kind {kind}" if kind else "")
            self._audit("message_ack_all", project or "*", detail=detail)  # type: ignore[attr-defined]
        self._json({"ok": True, "acked": n})  # type: ignore[attr-defined]

    def _msg_home(self) -> Any:
        from pathlib import Path

        return Path(self._db_path).parent  # type: ignore[attr-defined]

    def _get_messages_config(self) -> None:
        """GET /api/messages/config?project= -> effective channels / subscriptions (what `tq messages check` prints)."""
        from tqdaemon.messages import check

        qs: dict[str, Any] = self._query()  # type: ignore[attr-defined]
        project = (qs.get("project") or [""])[0]
        if not project:
            self._error("project is required")  # type: ignore[attr-defined]
            return
        canon = getattr(self, "_canonical_project", None)
        project = canon(project) if canon else project
        self._json({"ok": True, **check(self._msg_home(), project)})  # type: ignore[attr-defined]

    def _post_message_subscription(self) -> None:
        """POST /api/message-subscriptions {project, channel, mask[], min_severity?} (admin): writes messaging.yaml."""
        from tqdaemon.messages import set_subscription

        data: Any = self._read_json()  # type: ignore[attr-defined]
        if data is None:
            return
        mask = data.get("mask") or []
        if not isinstance(mask, list):
            self._error("mask must be a list")  # type: ignore[attr-defined]
            return
        try:
            set_subscription(
                self._msg_home(),
                str(data.get("project") or ""),
                str(data.get("channel") or ""),
                [str(m) for m in mask],
                min_severity=str(data.get("min_severity") or "info"),
            )
        except ValueError as exc:
            self._error(str(exc))  # type: ignore[attr-defined]
            return
        self._audit("message_subscription", project=str(data.get("project")), detail=str(data.get("channel")))  # type: ignore[attr-defined]
        self._json({"ok": True})  # type: ignore[attr-defined]

    def _get_messages_atom(self) -> None:
        """GET /api/messages.atom?project= : Atom feed of the latest messages (read scope)."""
        from tqdaemon.messages import atom_feed, list_messages

        qs: dict[str, Any] = self._query()  # type: ignore[attr-defined]
        project = (qs.get("project") or [""])[0] or None
        canon = getattr(self, "_canonical_project", None)
        if project and canon:
            project = canon(project)
        items = list_messages(self._rconn(), project=project, newest=True, limit=100)  # type: ignore[attr-defined]
        items.reverse()
        xml = atom_feed(
            items,
            title=f"tqdaemon messages{' - ' + project if project else ''}",
            feed_id=f"tqdaemon:messages:{project or 'all'}",
        )
        self._text(xml, content_type="application/atom+xml; charset=utf-8")  # type: ignore[attr-defined]
