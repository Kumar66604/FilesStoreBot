"""Admin-only upload and batch-link handlers."""

import asyncio
import time
from datetime import datetime, timezone

from pyrogram import Client, filters
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ..config import Settings
from ..services.files import FileService
from ..services.force_subscriptions import ForceSubscriptionService
from ..services.links import LinkService
from ..services.subscriptions import SubscriptionService
from ..services.shortener import ShortenerService
from ..state import BatchState


def forwarded_message_info(message):
    """Return the original chat and message IDs across Pyrogram versions."""
    origin = getattr(message, "forward_origin", None)
    if origin is not None and getattr(origin, "chat", None):
        return origin.chat.id, getattr(origin, "message_id", None)
    chat = getattr(message, "forward_from_chat", None)
    if chat:
        return chat.id, getattr(message, "forward_from_message_id", None)
    return None, None


def _admin_help_keyboard(active: str = "home") -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton("File tools", callback_data="adminhelp:files"),
            InlineKeyboardButton("Plans", callback_data="adminhelp:plans"),
        ],
        [
            InlineKeyboardButton("UPI", callback_data="adminhelp:upi"),
            InlineKeyboardButton("Access", callback_data="adminhelp:access"),
        ],
    ]
    if active != "home":
        buttons.append(
            [InlineKeyboardButton("Admin home", callback_data="adminhelp:home")]
        )
    return InlineKeyboardMarkup(buttons)


def _admin_help_text(section: str) -> str:
    pages = {
        "home": (
            "FilesStore Admin\n\n"
            "Use the sections below to manage files, plans, payments, and access.\n\n"
            "Admins bypass free-file limits and subscription checks.\n\n"
            "Use `/broadcast` to send a text or replied-to message to recorded users."
        ),
        "files": (
            "File tools\n\n"
            "Send media directly to the bot to store it.\n\n"
            "/link\nReply to a text or media message to create a file link.\n\n"
            "/batch\nCreate a link for a range of messages from the database channel.\n"
            "1. Send /batch\n2. Forward the first message\n3. Forward the last message\n\n"
            "/cancel\nCancel an active batch operation."
        ),
        "plans": (
            "Subscription plans\n\n"
            "/addpack ID STARS DAYS UPI_AMOUNT [NAME]\n"
            "Example: /addpack monthly 100 30 99 Monthly Plan\n\n"
            "/listpacks\nView all plans.\n\n"
            "/delpack ID\nRemove a plan. At least one plan must remain.\n\n"
            "/submode on|off|status\nControl subscription enforcement."
            "\n\nShortener verification\n"
            "/shortmode on|off|status\nToggle VPLINK verification.\n\n"
            "/shortapi API_KEY\nSet the VPLINK API key.\n\n"
            "/shorttime HOURS\nSet verification duration.\n\n"
            "/shorthelp POST_LINK\nSet the How to verify button link.\n\n"
            "/shorthelp status\nView the configured help link."
        ),
        "upi": (
            "UPI payments\n\n"
            "/addupi ID UPI_ID [LABEL]\n"
            "Example: /addupi primary example@upi Main Account\n\n"
            "/listupi\nView configured UPI accounts.\n\n"
            "/delupi ID\nRemove a UPI account.\n\n"
            "/approve USER_ID\nApprove a pending UPI payment.\n\n"
            "/cancelsub USER_ID\nRevoke an active subscription.\n\n"
            "Before approving, verify the UTR, amount, selected plan, and destination account."
        ),
        "access": (
            "Access control\n\n"
            "/addforce CHAT_ID join|request [NAME]\n"
            "Add or replace a required channel or group.\n\n"
            "/listforce\nView all required chats.\n\n"
            "/delforce CHAT_ID\nRemove a required chat.\n\n"
            "The bot must be an administrator in configured chats so it can verify membership and receive join requests."
        ),
    }
    return pages[section]


def register_admin_handlers(
    app: Client,
    settings: Settings,
    links: LinkService,
    files: FileService,
    state: BatchState,
    subscriptions: SubscriptionService,
    force_subscriptions: ForceSubscriptionService,
    shortener: ShortenerService,
) -> None:
    admin_only = filters.user(settings.admins)
    started_at = time.monotonic()

    async def _count(collection, *args, **kwargs) -> int | str:
        try:
            # Motor/PyMongo requires a filter, even for an unfiltered count.
            return await collection.count_documents(args[0] if args else {}, **kwargs)
        except Exception as error:
            return f"unavailable ({type(error).__name__})"

    async def _pack_count() -> int | str:
        try:
            return len(await subscriptions.list_packs())
        except Exception as error:
            return f"unavailable ({type(error).__name__})"

    @app.on_message(filters.command("status") & filters.private & admin_only)
    async def status_handler(client: Client, message) -> None:
        """Show operational details to configured admins only."""
        bot = await client.get_me()
        now = datetime.now(timezone.utc)
        uptime_seconds = int(time.monotonic() - started_at)
        days, remainder = divmod(uptime_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        uptime = f"{days}d {hours:02d}h {minutes:02d}m {seconds:02d}s"
        users, active_subscriptions, packs, force_chats = await asyncio.gather(
            _count(subscriptions._users, {"_id": {"$type": "number"}}),
            _count(subscriptions._subscriptions, {"subscription_until": {"$gt": now}}),
            _pack_count(),
            _count(force_subscriptions._collection),
        )
        subscription_mode = "ON" if await subscriptions.is_enabled() else "OFF"
        await message.reply(
            "    FilesStore Status    \n\n"
            "🤖 *Bot*\n"
            f"├ Username: `@{bot.username or 'unknown'}`\n"
            f"├ ID: `{bot.id}`\n"
            f"├ Uptime: `{uptime}`\n"
            f"└ Checked: `{now:%Y-%m-%d %H:%M:%S} UTC`\n\n"
            "🔐 *Access*\n"
            f"├ Admins: `{len(settings.admins)}`\n"
            f"└ IDs: `{', '.join(map(str, settings.admins))}`\n\n"
            "🗄️ *Database*\n"
            f"├ Users recorded: `{users}`\n"
            f"├ Active subscriptions: `{active_subscriptions}`\n"
            f"├ Subscription mode: `{'🟢 ON' if subscription_mode == 'ON' else '🔴 OFF'}`\n"
            f"├ Subscription catalog: `{packs}` document(s)\n"
            f"└ Force-subscription chats: `{force_chats}`\n\n"
            "⚙️ *Configuration*\n"
            f"├ DB channel: `{settings.db_channel}`\n"
            f"├ Workers: `{settings.workers}`\n"
            f"├ Auto-delete: `{settings.auto_delete_seconds}s`\n"
            f"├ Protect content: `{'🟢 ON' if settings.protect_content else '🔴 OFF'}`\n"
            f"└ Health port: `{settings.port}`"
        )

    @app.on_message(filters.command("broadcast") & filters.private & admin_only)
    async def broadcast_handler(client: Client, message) -> None:
        """Broadcast text or a replied-to message to recorded users."""
        source = message.reply_to_message
        text = " ".join(message.command[1:]).strip()
        if source is None and not text:
            await message.reply(
                "Usage:\n"
                "• `/broadcast Your message`\n"
                "• Reply to a text or media message with `/broadcast`"
            )
            return

        user_ids = []
        async for user in subscriptions._users.find({"_id": {"$type": "number"}}, {"_id": 1}):
            user_ids.append(int(user["_id"]))
        if not user_ids:
            await message.reply("No recorded users are available for broadcasting.")
            return

        await message.reply(f"Broadcast started for `{len(user_ids)}` recorded user(s).")
        sent = failed = 0
        for user_id in user_ids:
            try:
                if source is not None:
                    await source.copy(user_id)
                else:
                    await client.send_message(user_id, text)
                sent += 1
            except FloodWait as error:
                await asyncio.sleep(error.value)
                try:
                    if source is not None:
                        await source.copy(user_id)
                    else:
                        await client.send_message(user_id, text)
                    sent += 1
                except Exception:
                    failed += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)
        await message.reply(
            "Broadcast completed\n\n"
            f"✅ Sent: `{sent}`\n"
            f"❌ Failed: `{failed}`\n"
            f"👥 Total: `{len(user_ids)}`"
        )

    @app.on_message(filters.command("help") & filters.private & admin_only)
    async def admin_help_handler(_client: Client, message) -> None:
        await message.reply(
            _admin_help_text("home"), reply_markup=_admin_help_keyboard()
        )

    @app.on_callback_query(
        filters.regex(r"^adminhelp:(home|files|plans|upi|access)$") & admin_only
    )
    async def admin_help_section_handler(_client: Client, query) -> None:
        section = query.matches[0].group(1)
        await query.answer()
        await query.message.edit_text(
            _admin_help_text(section),
            reply_markup=_admin_help_keyboard(section),
        )

    @app.on_message(filters.command("addpack") & filters.private & admin_only)
    async def add_pack_handler(_client: Client, message) -> None:
        if len(message.command) < 5:
            await message.reply("Usage: /addpack ID STARS DAYS UPI_AMOUNT [NAME]")
            return
        try:
            pack_id, stars, days, upi_amount = message.command[1:5]
            pack = await subscriptions.add_pack(
                pack_id.lower(),
                " ".join(message.command[5:]) or pack_id,
                int(stars),
                int(days),
                upi_amount,
            )
        except (ValueError, TypeError) as error:
            await message.reply(f"Could not add pack: {error}")
            return
        await message.reply(
            f"Pack added: `{pack['id']}` - {pack['name']}, {pack['days']} days, {pack['stars']} Stars"
        )

    @app.on_message(filters.command("listpacks") & filters.private & admin_only)
    async def list_packs_handler(_client: Client, message) -> None:
        packs = await subscriptions.list_packs()
        await message.reply(
            "Subscription packs:\n"
            + "\n".join(
                f"- `{pack['id']}`: {pack['name']} | {pack['days']} days | {pack['stars']} Stars | Rs {pack['upi_amount']}"
                for pack in packs
            )
        )

    @app.on_message(filters.command("delpack") & filters.private & admin_only)
    async def delete_pack_handler(_client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /delpack ID")
            return
        try:
            deleted = await subscriptions.delete_pack(message.command[1].lower())
        except ValueError as error:
            await message.reply(str(error))
            return
        await message.reply("Pack deleted." if deleted else "Pack ID not found.")

    @app.on_message(filters.command("addupi") & filters.private & admin_only)
    async def add_upi_handler(_client: Client, message) -> None:
        if len(message.command) < 3:
            await message.reply("Usage: /addupi ID UPI_ID [LABEL]")
            return
        try:
            account = await subscriptions.add_upi_account(
                message.command[1].lower(),
                " ".join(message.command[3:]) or message.command[1],
                message.command[2],
            )
        except ValueError as error:
            await message.reply(f"Could not add UPI account: {error}")
            return
        await message.reply(
            f"UPI account added: `{account['id']}` - {account['label']}"
        )

    @app.on_message(filters.command("listupi") & filters.private & admin_only)
    async def list_upi_handler(_client: Client, message) -> None:
        accounts = await subscriptions.list_upi_accounts()
        if not accounts:
            await message.reply("No UPI accounts configured.")
            return
        await message.reply(
            "UPI accounts:\n"
            + "\n".join(
                f"- `{account['id']}`: {account['label']} - `{account['upi_id']}`"
                for account in accounts
            )
        )

    @app.on_message(filters.command("delupi") & filters.private & admin_only)
    async def delete_upi_handler(_client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /delupi ID")
            return
        deleted = await subscriptions.delete_upi_account(message.command[1].lower())
        await message.reply(
            "UPI account deleted." if deleted else "UPI account ID not found."
        )

    @app.on_message(filters.command("submode") & filters.private & admin_only)
    async def subscription_mode_handler(_client: Client, message) -> None:
        if len(message.command) < 2 or message.command[1].lower() not in {
            "on",
            "off",
            "status",
        }:
            await message.reply("Usage: /submode on|off|status")
            return
        action = message.command[1].lower()
        if action == "status":
            state = "ON" if await subscriptions.is_enabled() else "OFF"
            await message.reply(f"Subscription mode is currently {state}.")
            return
        enabled = action == "on"
        await subscriptions.set_enabled(enabled)
        await message.reply(
            "Subscription mode enabled. Free limits and payment checks are active."
            if enabled
            else "Subscription mode disabled. All users can download without payment checks."
        )

    @app.on_message(filters.command("shortmode") & filters.private & admin_only)
    async def shortener_mode_handler(_client: Client, message) -> None:
        if len(message.command) < 2 or message.command[1].lower() not in {"on", "off", "status"}:
            await message.reply("Usage: /shortmode on|off|status")
            return
        action = message.command[1].lower()
        if action == "status":
            config = await shortener.get_config()
            await message.reply(
                f"Shortener mode: {'ON' if config['enabled'] else 'OFF'}\n"
                f"Verification duration: {config['hours']} hour(s)\n"
                f"API key: {'configured' if config['api_key'] else 'not configured'}"
            )
            return
        await shortener.set_enabled(action == "on")
        await message.reply(f"Shortener mode {'enabled' if action == 'on' else 'disabled'}.")

    @app.on_message(filters.command("shortapi") & filters.private & admin_only)
    async def shortener_api_handler(client: Client, message) -> None:
        if len(message.command) < 2 or not message.command[1].strip():
            await message.reply("Usage: /shortapi YOUR_VPLINK_API_KEY")
            return
        await shortener.set_api_key(message.command[1].strip())
        try:
            await message.delete()
        except Exception:
            pass
        await client.send_message(message.from_user.id, "VPLINK API key saved securely.")

    @app.on_message(filters.command("shorttime") & filters.private & admin_only)
    async def shortener_time_handler(_client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /shorttime HOURS")
            return
        try:
            hours = int(message.command[1])
            await shortener.set_hours(hours)
        except (ValueError, TypeError) as error:
            await message.reply(str(error))
            return
        await message.reply(f"Shortener verification duration set to {hours} hour(s).")

    @app.on_message(filters.command("shorthelp") & filters.private & admin_only)
    async def shortener_help_handler(_client: Client, message) -> None:
        if len(message.command) < 2 or message.command[1].lower() == "status":
            config = await shortener.get_config()
            await message.reply(
                f"How to verify link: {config['help_url'] or 'not configured'}"
            )
            return
        try:
            await shortener.set_help_url(message.command[1].strip())
        except ValueError as error:
            await message.reply(str(error))
            return
        await message.reply("How to verify button link saved.")

    @app.on_message(filters.command("addforce") & filters.private & admin_only)
    async def add_force_handler(client: Client, message) -> None:
        if len(message.command) < 3:
            await message.reply("Usage: /addforce CHAT_ID join|request [NAME]")
            return
        try:
            chat_id = int(message.command[1])
            force = await force_subscriptions.add(
                client,
                chat_id,
                message.command[2].lower(),
                " ".join(message.command[3:]),
            )
        except (ValueError, TypeError) as error:
            await message.reply(f"Could not configure force subscription: {error}")
            return
        except Exception as error:
            await message.reply(
                "Could not access that chat. Add the bot to it as an administrator, then try again.\n"
                f"Telegram error: {error}"
            )
            return
        mode_text = "membership" if force["mode"] == "join" else "join request approval"
        await message.reply(
            f"Force subscription saved for {force['title']} ({mode_text}).\n{force['link']}"
        )

    @app.on_message(filters.command("listforce") & filters.private & admin_only)
    async def list_force_handler(_client: Client, message) -> None:
        forces = await force_subscriptions.list()
        if not forces:
            await message.reply("No force-subscription chats are configured.")
            return
        await message.reply(
            "Force-subscription chats:\n"
            + "\n".join(
                f"- `{force['chat_id']}` {force['title']} | {force['mode']} | {force['link']}"
                for force in forces
            )
        )

    @app.on_message(filters.command("delforce") & filters.private & admin_only)
    async def delete_force_handler(_client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /delforce CHAT_ID")
            return
        try:
            chat_id = int(message.command[1])
        except ValueError:
            await message.reply("CHAT_ID must be a number.")
            return
        await message.reply(
            "Force subscription removed."
            if await force_subscriptions.remove(chat_id)
            else "Chat ID not found."
        )

    @app.on_message(filters.command("approve") & filters.private & admin_only)
    async def approve_upi_handler(client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /approve USER_ID")
            return
        try:
            user_id = int(message.command[1])
        except ValueError:
            await message.reply("USER_ID must be a number.")
            return
        pending = await subscriptions.get_upi_pending(user_id)
        if not pending:
            await message.reply("No pending UPI payment was found for that user.")
            return
        pack = await subscriptions.get_pack(pending["pack_id"])
        if not pack:
            await message.reply("The pending payment's pack no longer exists.")
            return
        expiry = await subscriptions.activate(user_id, "upi", pack["days"])
        await subscriptions.clear_upi_pending(user_id)
        await client.send_message(
            user_id,
            f"UPI payment approved ✅\nYour subscription is active until {expiry:%Y-%m-%d %H:%M} UTC.",
        )
        await message.reply(
            f"Subscription activated for `{user_id}` until {expiry:%Y-%m-%d %H:%M} UTC."
        )

    @app.on_message(filters.command("cancelsub") & filters.private & admin_only)
    async def cancel_subscription_handler(client: Client, message) -> None:
        if len(message.command) < 2:
            await message.reply("Usage: /cancelsub USER_ID")
            return
        try:
            user_id = int(message.command[1])
        except ValueError:
            await message.reply("USER_ID must be a number.")
            return
        cancelled = await subscriptions.cancel(user_id)
        if not cancelled:
            await message.reply("No active subscription was found for that user.")
            return
        await client.send_message(
            user_id,
            "Your subscription has been cancelled by an administrator. You can still use any remaining free allowance.",
        )
        await message.reply(f"Subscription cancelled for `{user_id}`.")

    @app.on_message(filters.command("link") & filters.private & admin_only)
    async def link_reply_handler(client: Client, message) -> None:
        source = message.reply_to_message
        if source is None:
            await message.reply(
                "Reply /link to the text or media message you want to store."
            )
            return
        stored = await files.store(source, settings.db_channel)
        await message.reply(f"Link:\n{await links.make_link(client, stored.id)}")

    @app.on_callback_query(
        filters.regex(r"^upireview:(approve|decline):(-?\d+)$") & admin_only
    )
    async def review_upi_handler(client: Client, query) -> None:
        action, raw_user_id = query.matches[0].groups()
        user_id = int(raw_user_id)
        await query.answer()
        pending = await subscriptions.get_upi_pending(user_id)
        if not pending:
            await query.message.edit_text(
                f"UPI review already completed for `{user_id}`."
            )
            return
        if action == "decline":
            await subscriptions.clear_upi_pending(user_id)
            await client.send_message(
                user_id,
                "Your UPI payment proof was declined. Please check the payment details and submit a new proof if needed.",
            )
            await query.message.edit_text(f"UPI payment declined for `{user_id}`.")
            return
        pack = await subscriptions.get_pack(pending["pack_id"])
        if not pack:
            await query.message.edit_text(
                f"UPI review failed for `{user_id}`: the selected pack no longer exists."
            )
            return
        expiry = await subscriptions.activate(user_id, "upi", pack["days"])
        await subscriptions.clear_upi_pending(user_id)
        await client.send_message(
            user_id,
            f"UPI payment approved. Your subscription is active until {expiry:%Y-%m-%d %H:%M} UTC.",
        )
        await query.message.edit_text(
            f"UPI payment approved for `{user_id}`. Subscription active until {expiry:%Y-%m-%d %H:%M} UTC."
        )

    @app.on_message(filters.command("batch") & filters.private & admin_only)
    async def batch_handler(_client: Client, message) -> None:
        state.start(message.from_user.id)
        await message.reply(
            "Forward the FIRST message from the DB channel (or /cancel)."
        )

    @app.on_message(filters.command("cancel") & filters.private & admin_only)
    async def cancel_handler(_client: Client, message) -> None:
        state.cancel(message.from_user.id)
        await message.reply("Cancelled.")

    @app.on_message(
        filters.private
        & admin_only
        & ~filters.command(
            [
                "start",
                "help",
                "broadcast",
                "link",
                "submode",
                "shortmode",
                "shortapi",
                "shorttime",
                "shorthelp",
                "addforce",
                "listforce",
                "delforce",
                "batch",
                "cancel",
            ]
        )
    )
    async def admin_message_handler(client: Client, message) -> None:
        admin_id = message.from_user.id
        pending = state.get(admin_id)
        if pending:
            chat_id, message_id = forwarded_message_info(message)
            if chat_id != settings.db_channel or not message_id:
                await message.reply("Please forward a message from the DB channel.")
                return
            if pending["step"] == "first":
                pending.update(step="last", first=message_id)
                await message.reply("Now forward the LAST message.")
                return
            first, last = sorted((int(pending["first"]), message_id))
            state.cancel(admin_id)
            await message.reply(
                f"Batch link:\n{await links.make_link(client, first, last)}"
            )
            return
        if message.media:
            stored = await files.store(message, settings.db_channel)
            await message.reply(f"Link:\n{await links.make_link(client, stored.id)}")
