"""KDE GlobalShortcuts portal registration and local toggle socket name."""
import asyncio
import os
import time
import uuid

from PySide6.QtCore import QThread, Signal


APPLICATION_ID = "ChessLens"
SOCKET_NAME = f"chesslens-{os.getuid()}"


class PortalError(RuntimeError):
    def __init__(self, name, message):
        super().__init__(message)
        self.name = name


class GlobalShortcut(QThread):
    activated = Signal()
    status = Signal(str)

    def run(self):
        try:
            asyncio.run(self.register())
        except Exception as error:
            self.status.emit("Global shortcut unavailable")
            print("Shortcut:", error)

    async def register(self):
        from dbus_next import Message, Variant, MessageType
        from dbus_next.aio import MessageBus

        bus = await MessageBus().connect()

        interface = "org.freedesktop.portal.GlobalShortcuts"
        desktop = "org.freedesktop.portal.Desktop"
        path = "/org/freedesktop/portal/desktop"

        pending = {}
        session = None

        def handler(message):
            if message.message_type != MessageType.SIGNAL:
                return

            if message.interface == "org.freedesktop.portal.Request":
                future = pending.get(message.path)

                if future and not future.done():
                    future.set_result(message.body)

            elif (
                message.interface == interface
                and message.member == "Activated"
                and message.body[0] == session
                and message.body[1] == "toggle"
            ):
                self.activated.emit()

        bus.add_message_handler(handler)

        async def call(destination, object_path, iface, method, signature="", body=None):
            reply = await asyncio.wait_for(
                bus.call(Message(
                    destination=destination,
                    path=object_path,
                    interface=iface,
                    member=method,
                    signature=signature,
                    body=body or []
                )),
                timeout=6
            )

            if reply.message_type == MessageType.ERROR:
                raise PortalError(reply.error_name, str(reply.body))

            return reply.body

        async def request(method, signature, args, options=None):
            token = "cl" + uuid.uuid4().hex
            sender = bus.unique_name[1:].replace(".", "_")

            handle = f"{path}/request/{sender}/{token}"

            future = asyncio.get_running_loop().create_future()
            pending[handle] = future

            params = dict(options or {})
            params["handle_token"] = Variant("s", token)

            response_path = handle
            try:
                response = await call(
                    desktop, path, interface, method, signature, args + [params]
                )
                response_path = response[0]
                pending[response_path] = future
                begun = time.monotonic()

                while not future.done():
                    if self.isInterruptionRequested():
                        raise RuntimeError("Shortcut registration cancelled")
                    if time.monotonic() - begun > 120:
                        raise RuntimeError("Shortcut registration timed out")
                    await asyncio.sleep(0.1)

                code, results = future.result()
                if code != 0:
                    raise RuntimeError("Shortcut request declined")
                return results
            finally:
                pending.pop(handle, None)
                pending.pop(response_path, None)

        try:
            try:
                await call(
                    desktop, path, "org.freedesktop.host.portal.Registry",
                    "Register", "sa{sv}", [APPLICATION_ID, {}]
                )
            except PortalError as error:
                if error.name not in ("org.freedesktop.DBus.Error.UnknownInterface",
                                       "org.freedesktop.DBus.Error.UnknownMethod"):
                    raise

            for iface in [
                "org.freedesktop.portal.Request",
                interface
            ]:
                await call(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "AddMatch", "s",
                    [f"type='signal',sender='{desktop}',interface='{iface}'"]
                )

            results = await request(
                "CreateSession", "a{sv}", [],
                {
                    "session_handle_token": Variant(
                        "s", "cl" + uuid.uuid4().hex
                    )
                }
            )

            session = results["session_handle"].value

            results = await request(
                "BindShortcuts",
                "oa(sa{sv})sa{sv}",
                [
                    session,
                    [[
                        "toggle",
                        {
                            "description": Variant(
                                "s", "Toggle ChessLens practice analysis"
                            ),
                            "preferred_trigger": Variant(
                                "s", "CTRL+ALT+a"
                            )
                        }
                    ]],
                    ""
                ]
            )

            shortcuts = results.get("shortcuts")

            if shortcuts:
                for identity, info in shortcuts.value:
                    if identity == "toggle":
                        trigger = info.get("trigger_description")

                        if trigger and trigger.value:
                            self.status.emit(
                                "Global shortcut: " + trigger.value
                            )
                        else:
                            self.status.emit("Shortcut not assigned in KDE")
                        break
            else:
                self.status.emit("Shortcut not assigned in KDE")

            while not self.isInterruptionRequested():
                await asyncio.sleep(0.15)

        finally:
            bus.disconnect()
            await bus.wait_for_disconnect()
