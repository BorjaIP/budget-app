"""Cuentas (/accounts): linked banks, read-only consent, sync and disconnect; plus the bank callback page."""

import reflex as rx

from dashboard.components.card import card
from dashboard.components.empty_state import empty_state
from dashboard.components.icon import icon
from dashboard.components.notice import error_notice
from dashboard.components.page_header import page_header
from dashboard.templates import template

from .state import AGGREGATOR_HELP_URL, AccountRow, BankingState, ConnectionRow

_MUTED = rx.color("gray", 11)


def _heading(title, subtitle=None) -> rx.Component:
    """Card header for titles that come from state (card() takes plain strings only)."""
    return rx.flex(
        rx.vstack(
            rx.heading(title, as_="h2", size="3", weight="medium", color=rx.color("gray", 12)),
            rx.text(subtitle, size="1", color=_MUTED) if subtitle is not None else rx.fragment(),
            spacing="1",
            align="start",
        ),
        _read_only_badge(),
        justify="between",
        align="start",
        gap="1rem",
        width="100%",
    )


def _read_only_badge() -> rx.Component:
    return rx.badge(icon("lock", size=12), "Solo lectura", color_scheme="gray", variant="soft", radius="full")


def security_text(expiry: rx.Var | str) -> rx.Component:
    """The fixed explanation shown before connecting (docs/banking.md, security model)."""
    return rx.vstack(
        rx.heading("Cómo se conecta tu banco", as_="h3", size="3", weight="medium"),
        rx.text(
            "Te llevamos a la página de tu banco para que te identifiques allí. Nosotros nunca vemos tu usuario "
            "ni tu contraseña.",
            size="2",
        ),
        rx.text(
            "Lo que nos autorizas es ",
            rx.text.strong("solo leer"),
            ": cuentas, saldos y movimientos de las cuentas que marques. Con este permiso no se puede hacer "
            "ninguna operación: ni transferencias, ni domiciliaciones, ni cambios en tus cuentas.",
            size="2",
        ),
        rx.text(
            "El permiso caduca el ",
            rx.text.strong(expiry),
            ". Puedes retirarlo cuando quieras desde aquí, desde la app de tu banco o desde la página de "
            "consentimientos de Enable Banking.",
            size="2",
        ),
        rx.link("Cómo retirarlo en Enable Banking", href=AGGREGATOR_HELP_URL, is_external=True, size="1"),
        rx.text(
            "La contraseña se escribe en la página de tu banco y en ningún otro sitio.",
            size="1",
            color=_MUTED,
        ),
        spacing="2",
        align="start",
        width="100%",
    )


def _account_line(account: AccountRow) -> rx.Component:
    return rx.hstack(
        rx.text(account.name, size="2"),
        rx.spacer(),
        rx.cond(
            account.last4 != "",
            rx.text("···· " + account.last4, size="2", class_name="num", color=_MUTED),
        ),
        width="100%",
        align="center",
    )


def _connection_card(row: ConnectionRow) -> rx.Component:
    authorized = row.status == "authorized"
    syncing = BankingState.syncing_id == row.id
    actions = rx.flex(
        rx.cond(
            authorized,
            rx.button(
                icon("reload", size=14),
                rx.cond(syncing, "Sincronizando…", "Sincronizar ahora"),
                size="2",
                color_scheme="gray",
                high_contrast=True,
                loading=syncing,
                disabled=BankingState.syncing_id != -1,
                on_click=BankingState.sync_now(row.id),
            ),
            rx.button(
                "Volver a autorizar",
                size="2",
                color_scheme="gray",
                high_contrast=True,
                on_click=BankingState.open_connect(row.bank),
            ),
        ),
        rx.cond(
            row.status != "revoked",
            rx.button(
                "Desconectar",
                size="2",
                variant="soft",
                color_scheme="gray",
                on_click=BankingState.ask_disconnect(row.id, row.bank),
            ),
        ),
        gap="0.5rem",
        wrap="wrap",
    )
    return card(
        rx.vstack(
            _heading(row.bank, row.status_label),
            rx.vstack(rx.foreach(row.accounts, _account_line), spacing="1", width="100%"),
            rx.separator(size="4"),
            rx.cond(
                authorized,
                rx.text(
                    "El permiso caduca el ",
                    rx.text.span(row.valid_until, weight="medium"),
                    rx.cond(row.expires_soon, ". Quedan menos de 15 días: cuando caduque, vuelve a autorizar.", "."),
                    size="2",
                    color=rx.cond(row.expires_soon, rx.color("red", 11), _MUTED),
                ),
                rx.text(
                    rx.cond(
                        row.status == "revoked",
                        "Desconectado. Los movimientos ya importados se quedan.",
                        "El permiso ha caducado o se ha retirado en el banco. Vuelve a autorizar para seguir sincronizando.",
                    ),
                    size="2",
                    color=rx.cond(row.status == "revoked", _MUTED, rx.color("red", 11)),
                ),
            ),
            rx.text("Última sincronización: ", row.last_sync, size="2", color=_MUTED),
            actions,
            spacing="3",
            width="100%",
            align="start",
        ),
    )


def _how_to_configure() -> rx.Component:
    return card(
        rx.vstack(
            rx.text(
                "La conexión con el banco está desactivada porque falta la configuración de Enable Banking.",
                size="2",
            ),
            rx.text("1. Registra una aplicación en el panel de Enable Banking y descarga su clave .pem.", size="2"),
            rx.text("2. Guarda la clave fuera del repositorio, con permisos 600.", size="2"),
            rx.text(
                "3. Define ENABLE_BANKING_APP_ID y ENABLE_BANKING_KEY_PATH y reinicia la app.",
                size="2",
            ),
            rx.text("Los pasos completos están en docs/banking.md.", size="2", color=_MUTED),
            spacing="2",
            align="start",
        ),
        title="Cómo configurarlo",
    )


def _skeleton() -> rx.Component:
    return rx.vstack(*[rx.skeleton(height="9rem", width="100%") for _ in range(2)], spacing="4", width="100%")


def _connect_dialog() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.flex(
                rx.dialog.title("Conectar banco", margin="0"),
                _read_only_badge(),
                justify="between",
                align="center",
                gap="1rem",
            ),
            rx.dialog.description("Elige tu banco. Te llevaremos a su página para autorizar el acceso.", size="2", color=_MUTED),
            rx.vstack(
                rx.cond(
                    BankingState.aspsps_loading,
                    rx.skeleton(height="2.5rem", width="100%"),
                    rx.select(
                        BankingState.aspsps,
                        value=BankingState.aspsp_choice,
                        on_change=BankingState.set_aspsp_choice,
                        placeholder="Elige tu banco",
                        width="100%",
                        custom_attrs={"aria-label": "Banco"},
                    ),
                ),
                rx.cond(
                    BankingState.connect_error != "",
                    error_notice(BankingState.connect_error, BankingState.open_connect(BankingState.aspsp_choice)),
                ),
                rx.box(
                    security_text(rx.cond(BankingState.aspsp_choice != "", BankingState.consent_expiry, "…")),
                    padding="1rem",
                    border_radius="var(--radius-3)",
                    background=rx.color("gray", 2),
                    width="100%",
                ),
                rx.flex(
                    rx.dialog.close(rx.button("Cancelar", variant="soft", color_scheme="gray")),
                    rx.button(
                        "Continuar al banco",
                        color_scheme="gray",
                        high_contrast=True,
                        disabled=BankingState.aspsp_choice == "",
                        on_click=BankingState.start_connect,
                    ),
                    justify="end",
                    gap="0.5rem",
                    width="100%",
                ),
                spacing="4",
                margin_top="1rem",
                width="100%",
            ),
            max_width="34rem",
        ),
        open=BankingState.show_connect,
        on_open_change=BankingState.set_show_connect,
    )


def _disconnect_dialog() -> rx.Component:
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title("Desconectar " + BankingState.disconnect_bank),
            rx.alert_dialog.description(
                "Se retira el permiso de lectura en Enable Banking y, si el banco lo permite, también en el banco. "
                "Los movimientos ya importados se quedan.",
                size="2",
            ),
            rx.flex(
                rx.alert_dialog.cancel(rx.button("Cancelar", variant="soft", color_scheme="gray")),
                rx.alert_dialog.action(
                    rx.button("Desconectar", color_scheme="red", on_click=BankingState.confirm_disconnect)
                ),
                justify="end",
                gap="0.5rem",
                margin_top="1rem",
            ),
        ),
        open=BankingState.show_disconnect,
        on_open_change=BankingState.set_show_disconnect,
    )


@template(route="/accounts", title="Cuentas", on_load=BankingState.load_accounts)
def accounts() -> rx.Component:
    return rx.vstack(
        page_header(
            "Cuentas",
            "Bancos conectados en modo solo lectura: saldos y movimientos, nunca operaciones.",
            rx.cond(
                BankingState.configured,
                rx.button("Conectar banco", color_scheme="gray", high_contrast=True, on_click=BankingState.open_connect("")),
            ),
        ),
        rx.cond(
            BankingState.is_loading,
            _skeleton(),
            rx.cond(
                ~BankingState.configured,
                _how_to_configure(),
                rx.vstack(
                    rx.cond(
                        BankingState.load_error,
                        error_notice("No se pudieron cargar las cuentas.", BankingState.load_accounts),
                    ),
                    rx.cond(
                        BankingState.connections.length() > 0,
                        rx.vstack(rx.foreach(BankingState.connections, _connection_card), spacing="4", width="100%"),
                        rx.cond(
                            ~BankingState.load_error,
                            empty_state(
                                "accounts",
                                "Aún no hay bancos conectados",
                                "Conecta tu banco para traer saldos y movimientos sin subir extractos. "
                                "El acceso es de solo lectura y caduca solo.",
                                "Conectar banco",
                                BankingState.open_connect(""),
                            ),
                        ),
                    ),
                    spacing="4",
                    width="100%",
                ),
            ),
        ),
        _connect_dialog(),
        _disconnect_dialog(),
        spacing="6",
        width="100%",
    )


def _callback_body() -> rx.Component:
    back = rx.link(rx.button("Ir a Cuentas", color_scheme="gray", high_contrast=True), href="/accounts")
    return rx.match(
        BankingState.callback_status,
        ("loading", rx.skeleton(height="8rem", width="100%")),
        (
            "ok",
            card(
                rx.vstack(
                    _heading("Conectado: " + BankingState.callback_bank),
                    rx.vstack(rx.foreach(BankingState.callback_accounts, _account_line), spacing="1", width="100%"),
                    rx.text(
                        "El permiso caduca el ",
                        rx.text.span(BankingState.callback_valid_until, weight="medium"),
                        ". Puedes retirarlo cuando quieras desde Cuentas, desde la app de tu banco o desde Enable Banking.",
                        size="2",
                        color=_MUTED,
                    ),
                    rx.text("Pulsa «Sincronizar ahora» en Cuentas para traer los movimientos.", size="2", color=_MUTED),
                    back,
                    spacing="3",
                    align="start",
                    width="100%",
                ),
            ),
        ),
        card(
            rx.vstack(
                rx.text(BankingState.callback_message, size="2", color=rx.color("red", 11), custom_attrs={"role": "alert"}),
                back,
                spacing="3",
                align="start",
            ),
            title="No se ha conectado el banco",
        ),
    )


@template(route="/banking/callback", title="Conectando banco", on_load=BankingState.finish_connect)
def banking_callback() -> rx.Component:
    return rx.vstack(page_header("Conectar banco"), _callback_body(), spacing="6", width="100%")
