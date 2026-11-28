"""Telegram notifier for firmware release alerts using httpx."""

import html
import logging

import httpx

from src.draytek_client import FirmwareInfo

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Sends notifications to Telegram via Bot API."""

    def __init__(self, bot_token: str | None = None, chat_id: str | None = None):
        self.bot_token = bot_token.strip() if bot_token else None
        self.chat_id = chat_id.strip() if chat_id else None

    def is_configured(self) -> bool:
        """Check if both bot token and chat id are provided."""
        return bool(self.bot_token and self.chat_id)

    def send_message(self, text: str, disable_web_page_preview: bool = True) -> bool:
        """Send a formatted HTML message to the configured Telegram chat."""
        if not self.is_configured():
            logger.warning("Telegram Bot Token or Chat ID not configured. Skipping notification.")
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_web_page_preview,
        }

        try:
            resp = httpx.post(url, json=payload, timeout=15.0)
            if resp.status_code == 200:
                logger.info("Successfully sent Telegram notification.")
                return True
            else:
                clean_err = resp.text.replace(self.bot_token, "***") if self.bot_token else resp.text
                logger.error("Failed to send Telegram message: HTTP %s - %s", resp.status_code, clean_err)
                return False
        except httpx.HTTPError as e:
            clean_err = str(e).replace(self.bot_token, "***") if self.bot_token else str(e)
            logger.error("Exception occurred while sending Telegram notification: %s", clean_err)
            return False

    def send_firmware_alert(self, info: FirmwareInfo) -> bool:
        """Format and send firmware alert message for a single model."""
        return self.send_firmware_alerts([info])

    def send_firmware_alerts(self, infos: list[FirmwareInfo]) -> bool:
        """Format and send a firmware alert message for one or more models sharing a release."""
        if not infos:
            return False

        primary = infos[0]
        brand_name = primary.brand.upper()
        unique_names = list(dict.fromkeys(item.model_name for item in infos))
        escaped_names = ", ".join(html.escape(name) for name in unique_names)
        device_label = "Thiết bị" if len(unique_names) == 1 else f"Thiết bị ({len(unique_names)})"

        ver_str = primary.version if primary.version.lower().startswith("v") else f"v{primary.version}"
        version = html.escape(ver_str)
        release_date = html.escape(primary.release_date or "Chưa rõ")

        lines = [
            f"🚀 <b>CẬP NHẬT FIRMWARE {brand_name} MỚI</b>",
            "",
            f"📌 <b>{device_label}:</b> {escaped_names}",
            f"🏷 <b>Phiên bản:</b> <code>{version}</code>",
            f"🗓 <b>Ngày phát hành:</b> {release_date}",
            "",
            "🔗 <b>Tài liệu & Tải về:</b>",
        ]

        if primary.release_note_url:
            lines.append(f'• 📄 <a href="{primary.release_note_url}">Xem Release Notes (PDF)</a>')

        if primary.firmware_zip_url:
            size_txt = f" ({primary.firmware_size})" if primary.firmware_size else ""
            zip_label = html.escape(primary.firmware_zip_name or "Firmware ZIP")
            lines.append(f'• 💾 <a href="{primary.firmware_zip_url}">Tải {zip_label}{size_txt}</a>')

        match primary.brand.lower():
            case "hikvision":
                folder_label = "Xem Trang Sản Phẩm Hikvision"
            case "draytek":
                folder_label = "Mở Thư mục Firmware"
            case "tplink":
                folder_label = "Mở Trang Hỗ Trợ TP-Link"
            case _:
                folder_label = "Mở Thư mục Firmware"

        lines.append(f'• 📂 <a href="{primary.version_dir_url}">{folder_label}</a>')

        if primary.changelog:
            clean_log = primary.changelog.strip()
            lines_log = [line.strip() for line in clean_log.splitlines() if line.strip()]
            if lines_log:
                preview_lines = lines_log[:6]
                if len(lines_log) > 6:
                    preview_lines.append("...")
                preview_text = html.escape("\n".join(preview_lines))
                lines.append("")
                lines.append(f"📝 <b>Điểm mới / Cập nhật:</b>\n<pre>{preview_text}</pre>")

        message = "\n".join(lines)
        return self.send_message(message)

    def send_check_failures(self, failures: list[dict[str, str | bool]]) -> bool:
        """Alert that some models could not be checked.

        Each failure dict has keys: name, brand, reason, is_new (bool) and optionally since.
        """
        if not failures:
            return False

        lines = [
            f"⚠️ <b>LỖI KIỂM TRA FIRMWARE</b> ({len(failures)} model)",
            "",
            "Các model sau không kiểm tra được, có thể đang bỏ lỡ bản firmware mới:",
            "",
        ]
        for item in failures:
            badge = "🆕 " if item.get("is_new") else ""
            brand = html.escape(str(item.get("brand", "")).upper())
            name = html.escape(str(item.get("name", "")))
            reason = html.escape(str(item.get("reason", "Không rõ nguyên nhân")))
            since = item.get("since")
            since_txt = f"\n   <i>Lỗi từ: {html.escape(str(since))}</i>" if since else ""
            lines.append(f"• {badge}<b>[{brand}] {name}</b>\n   {reason}{since_txt}")

        lines.extend(["", "Bot chỉ nhắc lại khi có model lỗi mới hoặc khi model đã hoạt động lại."])
        return self.send_message("\n".join(lines))

    def send_check_recovered(self, names: list[str]) -> bool:
        """Alert that previously failing models can be checked again."""
        if not names:
            return False
        escaped = "\n".join(f"• {html.escape(name)}" for name in names)
        message = f"✅ <b>KIỂM TRA FIRMWARE ĐÃ HOẠT ĐỘNG LẠI</b>\n\n{escaped}"
        return self.send_message(message)

    def send_test_message(self) -> bool:
        """Send a test message to verify Telegram bot setup."""
        test_msg = (
            "🤖 <b>Firmware Release Tracker - Test Notification</b>\n\n"
            "✅ Kết nối Telegram Bot thành công!\n"
            "Hệ thống theo dõi firmware đã sẵn sàng hoạt động."
        )
        return self.send_message(test_msg)
