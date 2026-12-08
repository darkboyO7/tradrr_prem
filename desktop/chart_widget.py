"""Trading Intelligence Platform — Native Qt Interactive Candlestick & VWAP Chart Widget.

Renders live intraday OHLCV candlesticks, session VWAP curve, and Entry / Stop Loss / Target
price levels directly via QPainter without any browser or WebView dependency.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


class LiveCandlestickChartWidget(QWidget):
    """Native Windows Qt chart widget for live intraday candles + Entry/SL/Target levels."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setMouseTracking(True)
        self._candles: list[dict[str, Any]] = []
        self._entry: float = 0.0
        self._stop: float = 0.0
        self._target: float = 0.0
        self._signal: str = "NO-TRADE"
        self._symbol: str = "NSE:TCS"
        self._currency: str = "INR"
        self._market: str = "NSE"
        self._status_message: str = ""
        self._is_live_verified: bool = False
        self._is_market_open: bool = False
        self._hover_pos: QPointF | None = None

    def update_chart_data(
        self,
        candles: list[dict[str, Any]],
        symbol: str,
        signal: str,
        entry: float,
        stop: float,
        target: float,
        currency: str = "INR",
        market: str = "NSE",
        status_message: str = "",
        is_live_verified: bool = False,
        is_market_open: bool = False,
    ) -> None:
        """Incrementally update chart state and trigger repaint only when needed."""
        self._candles = list(candles[-65:]) if candles else []
        self._symbol = symbol
        self._signal = signal
        self._entry = float(entry or 0.0)
        self._stop = float(stop or 0.0)
        self._target = float(target or 0.0)
        self._currency = currency
        self._market = market
        self._status_message = status_message
        self._is_live_verified = is_live_verified
        self._is_market_open = is_market_open
        self.update()

    def set_candles(
        self,
        candles: list[dict[str, Any]],
        symbol: str | None = None,
        signal: str = "NO-TRADE",
        entry: float = 0.0,
        stop: float = 0.0,
        target: float = 0.0,
        currency: str | None = None,
        market: str | None = None,
        status_message: str = "",
        is_live_verified: bool = False,
        is_market_open: bool = False,
    ) -> None:
        """Compatibility wrapper around update_chart_data for secondary analysis views."""
        self.update_chart_data(
            candles=candles,
            symbol=symbol or self._symbol,
            signal=signal,
            entry=entry,
            stop=stop,
            target=target,
            currency=currency or self._currency,
            market=market or self._market,
            status_message=status_message,
            is_live_verified=is_live_verified,
            is_market_open=is_market_open,
        )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._hover_pos = event.position()
        self.update()

    def leaveEvent(self, event: Any) -> None:
        self._hover_pos = None
        self.update()

    def _fmt_price(self, val: float) -> str:
        if self._market in ("FOREX", "QUOTEX") and val < 250.0 and self._currency != "INR":
            return f"{val:,.5f}"
        if self._currency == "INR" or self._market in ("NSE", "BSE"):
            return f"₹{val:,.2f}"
        if self._currency in ("USD", "USDT"):
            return f"${val:,.2f}"
        return f"{val:,.2f}"

    @staticmethod
    def _calc_ema(closes: list[float], period: int) -> list[float | None]:
        """Compute exponential moving average across candle closes."""
        if not closes or len(closes) < 2:
            return [None] * len(closes)
        k = 2.0 / (period + 1.0)
        ema_arr: list[float | None] = []
        if len(closes) < period:
            seed = sum(closes) / len(closes)
            cur = seed
            for val in closes:
                cur = (val - cur) * k + cur
                ema_arr.append(cur)
            return ema_arr
        sma = sum(closes[:period]) / period
        cur = sma
        for i, val in enumerate(closes):
            if i < period - 1:
                ema_arr.append(None)
            elif i == period - 1:
                ema_arr.append(cur)
            else:
                cur = (val - cur) * k + cur
                ema_arr.append(cur)
        return ema_arr

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = self.rect()
        painter.fillRect(rect, QColor("#090909"))

        # Border
        border_pen = QPen(QColor("#2B2B2B"), 1)
        painter.setPen(border_pen)
        painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)

        if not self._candles:
            painter.setPen(QColor("#707070"))
            font = QFont("Segoe UI", 12, QFont.Weight.DemiBold)
            painter.setFont(font)
            msg = self._status_message or f"No live chart candles available for {self._symbol}"
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, msg)
            painter.end()
            return

        left_pad = 18.0
        right_pad = 115.0
        top_pad = 32.0
        bottom_pad = 28.0

        plot_w = max(80.0, rect.width() - left_pad - right_pad)
        plot_h = max(80.0, rect.height() - top_pad - bottom_pad)
        plot_rect = QRectF(left_pad, top_pad, plot_w, plot_h)

        # Calculate min/max price including active Entry/SL/Target if within reasonable proximity
        highs = [float(c.get("high", 0.0)) for c in self._candles]
        lows = [float(c.get("low", 0.0)) for c in self._candles if float(c.get("low", 0.0)) > 0]
        if not highs or not lows:
            painter.end()
            return

        min_p = min(lows)
        max_p = max(highs)
        if self._signal in ("BUY", "SELL"):
            for lvl in (self._entry, self._stop, self._target):
                if lvl > 0 and min_p * 0.85 <= lvl <= max_p * 1.15:
                    min_p = min(min_p, lvl)
                    max_p = max(max_p, lvl)

        span = max(max_p - min_p, max_p * 0.002, 1e-5)
        min_p -= span * 0.08
        max_p += span * 0.08
        span = max_p - min_p

        def price_to_y(p: float) -> float:
            ratio = (p - min_p) / span
            return plot_rect.bottom() - ratio * plot_rect.height()

        # Draw horizontal grid lines + price labels
        grid_pen = QPen(QColor("#1B1B1B"), 1, Qt.PenStyle.DotLine)
        label_font = QFont("Segoe UI", 8)
        painter.setFont(label_font)
        steps = 5
        for i in range(steps + 1):
            p_val = min_p + (span * i / steps)
            y = price_to_y(p_val)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot_rect.left(), y), QPointF(plot_rect.right(), y))
            painter.setPen(QColor("#A0A0A0"))
            painter.drawText(
                QRectF(plot_rect.right() + 6, y - 9, right_pad - 10, 18),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fmt_price(p_val),
            )

        # Header caption inside chart
        header_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(header_font)
        painter.setPen(QColor("#A0A0A0"))
        if self._market == "QUOTEX":
            title_prefix = "IMPORTED HISTORICAL DATA (READ-ONLY)"
        elif self._is_live_verified and self._is_market_open:
            title_prefix = "LIVE INTRADAY PRICE"
        elif not self._is_market_open:
            title_prefix = "HISTORICAL / LAST SESSION"
        else:
            title_prefix = "CACHED INTRADAY PRICE"
        last_ts = str(self._candles[-1].get("timestamp", ""))[:19] if self._candles else ""
        ts_tag = f"  [{last_ts} UTC]" if last_ts else ""
        legend_w = 215.0
        header_rect = QRectF(left_pad, 6, max(120.0, plot_w - legend_w - 8.0), 20)
        full_hdr = f"{title_prefix} — {self._symbol} ({len(self._candles)} bars){ts_tag}"
        elided_hdr = painter.fontMetrics().elidedText(full_hdr, Qt.TextElideMode.ElideRight, int(header_rect.width()))
        painter.drawText(
            header_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided_hdr,
        )
        leg_x = left_pad + plot_w - legend_w
        legend_font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        painter.setFont(legend_font)
        painter.setPen(QColor("#D6A84B"))
        painter.drawText(QRectF(leg_x, 6, 65, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "— VWAP")
        painter.setPen(QColor("#3987FF"))
        painter.drawText(QRectF(leg_x + 70, 6, 70, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "— EMA20")
        painter.setPen(QColor("#A855F7"))
        painter.drawText(QRectF(leg_x + 145, 6, 70, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "— EMA50")

        # Draw Candlesticks & compute running session VWAP + indicators
        n = len(self._candles)
        step_x = plot_w / max(n, 1)
        body_w = max(3.0, min(14.0, step_x * 0.68))

        closes = [float(c.get("close", 0.0)) for c in self._candles]
        ema20 = self._calc_ema(closes, 20)
        ema50 = self._calc_ema(closes, 50)
        raw_vols = [max(0.0, float(c.get("volume", 0.0) or 0.0)) for c in self._candles]
        has_real_volume = any(v > 0.0 for v in raw_vols)
        max_vol = max(raw_vols) if has_real_volume else 1.0
        vol_plot_h = plot_rect.height() * 0.16

        cum_pv = 0.0
        cum_v = 0.0
        vwap_points: list[QPointF] = []
        hovered_idx: int | None = None

        for idx, c in enumerate(self._candles):
            o_p = float(c.get("open", 0.0))
            h_p = float(c.get("high", o_p))
            l_p = float(c.get("low", o_p))
            c_p = float(c.get("close", o_p))
            vol_raw = max(0.0, float(c.get("volume", 0.0) or 0.0))
            eff_vol = vol_raw if has_real_volume else 1.0

            cx = plot_rect.left() + (idx + 0.5) * step_x
            if self._hover_pos and abs(self._hover_pos.x() - cx) <= step_x * 0.5:
                hovered_idx = idx

            tp = (h_p + l_p + c_p) / 3.0
            cum_pv += tp * eff_vol
            cum_v += eff_vol
            vwap_val = cum_pv / max(cum_v, 1e-9)
            vwap_points.append(QPointF(cx, price_to_y(vwap_val)))

            is_bull = c_p >= o_p
            color = QColor("#22C55E") if is_bull else QColor("#EF4444")

            # Draw volume bar ONLY when real positive volume exists (never fabricate bars on zero-volume OTC exports)
            if has_real_volume and vol_raw > 0.0:
                v_h = max(2.0, (vol_raw / max(max_vol, 1e-9)) * vol_plot_h)
                v_rect = QRectF(cx - body_w / 2.0, plot_rect.bottom() - v_h, body_w, v_h)
                v_col = QColor(34, 197, 94, 60) if is_bull else QColor(239, 68, 68, 60)
                painter.fillRect(v_rect, v_col)

            # Wick
            painter.setPen(QPen(color, 1.3))
            painter.drawLine(QPointF(cx, price_to_y(h_p)), QPointF(cx, price_to_y(l_p)))

            # Body
            y_open = price_to_y(o_p)
            y_close = price_to_y(c_p)
            top_y = min(y_open, y_close)
            body_h = max(2.0, abs(y_close - y_open))
            body_rect = QRectF(cx - body_w / 2.0, top_y, body_w, body_h)
            painter.fillRect(body_rect, color)

        # Draw VWAP line (amber)
        if len(vwap_points) >= 2:
            vwap_path = QPainterPath(vwap_points[0])
            for pt in vwap_points[1:]:
                vwap_path.lineTo(pt)
            painter.setPen(QPen(QColor("#D6A84B"), 1.8))
            painter.drawPath(vwap_path)

        # Draw EMA 20 line (cyan)
        ema20_pts = [
            QPointF(plot_rect.left() + (i + 0.5) * step_x, price_to_y(val))
            for i, val in enumerate(ema20)
            if val is not None
        ]
        if len(ema20_pts) >= 2:
            path20 = QPainterPath(ema20_pts[0])
            for pt in ema20_pts[1:]:
                path20.lineTo(pt)
            painter.setPen(QPen(QColor("#3987FF"), 1.4))
            painter.drawPath(path20)

        # Draw EMA 50 line (purple)
        ema50_pts = [
            QPointF(plot_rect.left() + (i + 0.5) * step_x, price_to_y(val))
            for i, val in enumerate(ema50)
            if val is not None
        ]
        if len(ema50_pts) >= 2:
            path50 = QPainterPath(ema50_pts[0])
            for pt in ema50_pts[1:]:
                path50.lineTo(pt)
            painter.setPen(QPen(QColor("#A855F7"), 1.4))
            painter.drawPath(path50)

        # Draw Entry, Stop Loss, and Target overlays when BUY or SELL
        def draw_level_line(price_val: float, label: str, hex_color: str) -> None:
            if price_val <= 0 or not (min_p <= price_val <= max_p):
                return
            y_lvl = price_to_y(price_val)
            col = QColor(hex_color)
            pen = QPen(col, 1.4, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(plot_rect.left(), y_lvl), QPointF(plot_rect.right(), y_lvl))

            tag_rect = QRectF(plot_rect.right() + 4, y_lvl - 9, right_pad - 8, 18)
            painter.fillRect(tag_rect, col)
            painter.setPen(QColor("#090909"))
            painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
            painter.drawText(
                tag_rect,
                Qt.AlignmentFlag.AlignCenter,
                f"{label} {self._fmt_price(price_val)}",
            )

        if self._signal in ("BUY", "SELL"):
            draw_level_line(self._entry, "ENTRY", "#3987FF")
            draw_level_line(self._stop, "STOP", "#EF4444")
            draw_level_line(self._target, "TARGET", "#22C55E")

        # Hover inspection bar
        if hovered_idx is not None and 0 <= hovered_idx < len(self._candles):
            hc = self._candles[hovered_idx]
            ts_str = str(hc.get("timestamp", ""))[-14:-6] or str(hc.get("timestamp", ""))[:16]
            vol_val = float(hc.get("volume", 0.0) or 0.0)
            vol_str = "N/A" if not has_real_volume else (f"{vol_val:,.0f}" if vol_val >= 1 else f"{vol_val:.2f}")
            info = (
                f"Bar [{ts_str}]   O: {self._fmt_price(float(hc.get('open', 0)))}   "
                f"H: {self._fmt_price(float(hc.get('high', 0)))}   "
                f"L: {self._fmt_price(float(hc.get('low', 0)))}   "
                f"C: {self._fmt_price(float(hc.get('close', 0)))}   "
                f"Vol: {vol_str}"
            )
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            painter.setPen(QColor("#F5F5F5"))
            painter.drawText(
                QRectF(left_pad, rect.height() - 22, plot_w, 18),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                info,
            )

        painter.end()
