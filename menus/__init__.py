"""Adds classes and functions to easily make menus in Discord views."""

import asyncio
import contextlib
from typing import Any, Callable, Optional

import nextcord
from nextcord import ActionRow, Interaction, Section
from nextcord.components import (
    Button,
    ChannelSelect,
    Component,
    Container,
    InteractiveComponent,
    RoleSelect,
    SelectOption,
    StringSelect,
    TextDisplay,
)
from nextcord.utils import MISSING
from nextcord.ui import View, Item
from nextcord.enums import ComponentType

from menus.callbacks import action_callback

"""Original BotMenu view with UI elements"""

class BotMenu(View):
    """Represents a menu for the bot to use.

    Parameters
    ----------
    View : nextcord.ui.View
        The base nextcord View.
    """

    def __init__(self, user_id: int, embed: Optional[nextcord.Embed] = None) -> None:
        View.__init__(self)
        self.embed = embed
        self.values: dict = {}
        self.action: str | None = None
        self.user: int = user_id
        self.message_id: int | None = None

    def add_button(
        self,
        label: str,
        callback: Callable,
        style: nextcord.ButtonStyle = nextcord.ButtonStyle.grey,
        row: int | None = None,
    ) -> None:
        """Adds a button to the menu.

        Parameters
        ----------
        label : str
            The text to display on the button.
        callback : Callable
            A callback function for after the button is pressed.
        style : nextcord.ButtonStyle
            The style of the button.
        """

        class MenuButton(nextcord.ui.Button):
            """Represents a button in the menu."""

            def __init__(self):
                nextcord.ui.Button.__init__(self, label=label, style=style, row=row)

            async def callback(self, interaction: nextcord.Interaction):
                await callback(self, interaction)

        View.add_item(self, MenuButton())

    async def add_continue_buttons(self) -> None:
        """Adds continue and cancel buttons to the menu."""
        self.add_button(
            "Continue",
            await action_callback("continue", self.user),
            nextcord.ButtonStyle.green,
        )
        self.add_button(
            "Cancel",
            await action_callback("cancel", self.user),
            nextcord.ButtonStyle.red,
        )

    async def add_action_buttons(self, items: list[str], author: int) -> None:
        """Adds buttons for each item in the list."""
        for item in items:
            self.add_button(
                item.capitalize(),
                await action_callback(item, author),
                nextcord.ButtonStyle.grey,
            )

    def get_child(self, custom_id: str) -> nextcord.ui.Item | None:
        """Gets a child button by its custom id."""
        for child in self.children:
            if hasattr(child, "custom_id") and child.custom_id == custom_id:
                return child
        return None

    async def send(self, interaction: nextcord.Interaction) -> None:
        """Sends the menu to the interaction."""
        self.action = None
        if self.embed:
            await interaction.send(embed=self.embed, view=self)
        else:
            await interaction.send(view=self)
        self.message_id = (await interaction.original_message()).id

    async def wait_for_action(self, client: nextcord.Client) -> bool:
        """
        Waits for an action to be associated with the menu.
        Returns True if an action was received, False if it timed out.
        """

        def button_check(interaction: nextcord.Interaction) -> bool:
            if not interaction.message or (
                self.message_id and interaction.message.id != self.message_id
            ):
                # This is to prevent interactions with other menus activating the check
                return False
            if interaction.user is None:  # No user associated with the interaction?
                return False
            if (
                interaction.type is not nextcord.InteractionType.component
                or interaction.data is None
            ):  # Interaction is not a button press
                return False
            if (
                interaction.user.id == self.user
                and interaction.data.get("component_type") == 2
            ):  # Button
                return True
            return False

        try:
            await client.wait_for("interaction", check=button_check, timeout=180)
            return True
        except asyncio.TimeoutError:
            return False

    async def edit(self, interaction: nextcord.Interaction) -> None:
        """Edits the menu in the interaction."""
        self.action = None
        if self.embed:
            msg = await interaction.edit_original_message(embed=self.embed, view=self)
        else:
            msg = await interaction.edit_original_message(view=self)
        self.message_id = msg.id

    def clear_entry_fields(self) -> None:
        """Clears all children of the view that are not buttons."""
        items_to_remove: list[Item] = []
        for child in self.children:  # Skip buttons
            if child.type == ComponentType.role_select:
                items_to_remove.append(child)

        for item in items_to_remove:
            self.remove_item(item)


# Maps the friendly style names used by the old BotMenu to V2 button factories.
_STYLE_FACTORIES = {
    "grey": Button.as_secondary,
    "primary": Button.as_primary,
    "blue": Button.as_primary,
    "green": Button.as_success,
    "red": Button.as_danger,
}


class BotMenuV2:
    """A Components V2 menu with a single shared interaction callback.

    Parameters
    ----------
    user_id : int
        The id of the user allowed to interact with the menu.
    title : str, optional
        Rendered as a heading ``TextDisplay``.
    description : str, optional
        Rendered as a body ``TextDisplay``.
    color : int, optional
        Accent color of the surrounding ``Container``.
    """

    def __init__(
        self,
        user_id: int,
        *,
        title: Optional[str] = None,
        description: Optional[str] = None,
        color: Optional[int] = None,
    ) -> None:
        self.user = user_id
        self.title = title
        self.description = description
        self.color = color
        self.action: str | None = None
        self.values: dict[str, list[str]] = {}
        self.message_id: int | None = None
        self._buttons: list[Button] = []
        self._selects: list[InteractiveComponent] = []
        self._action_future: Optional[asyncio.Future] = None

    # build the components

    def set_text(
        self,
        *,
        title: Any = MISSING,
        description: Any = MISSING,
        color: Any = MISSING,
    ) -> None:
        """Updates the title/description/accent color of the menu."""
        if title is not MISSING:
            self.title = title
        if description is not MISSING:
            self.description = description
        if color is not MISSING:
            self.color = color


    def clear_items(self) -> None:
        """Removes all buttons and selects (keeps the text content)."""
        self._buttons.clear()
        self._selects.clear()

    def add_button(self, label: str, action: str, style: str = "grey") -> Button:
        """Adds a button.

        ``action`` becomes part of the button's ``custom_id``
        (``btn:<action>``), which is how the shared callback knows what was
        pressed.
        """
        factory = _STYLE_FACTORIES.get(style, Button.as_secondary)
        button = factory(label=label, custom_id=f"btn:{action}")
        self._buttons.append(button)
        return button

    def add_continue_buttons(self) -> None:
        """Adds continue and cancel buttons to the menu."""
        self.add_button("Continue", "continue", "green")
        self.add_button("Cancel", "cancel", "red")

    def add_role_select(
        self, key: str, *, placeholder: Any = MISSING, max_values: Any = MISSING
    ) -> RoleSelect:
        """Adds a role select whose selection is stored under ``menu.values[key]``."""
        select = RoleSelect(
            custom_id=f"sel:{key}", placeholder=placeholder, max_values=max_values
        )
        self._selects.append(ActionRow([select]))
        return select

    def add_channel_select(
        self,
        key: str,
        *,
        placeholder: Any = MISSING,
        max_values: Any = MISSING,
        channel_types: Any = MISSING,
    ) -> ChannelSelect:
        """Adds a channel select whose selection is stored under ``menu.values[key]``."""
        select = ChannelSelect(
            custom_id=f"sel:{key}",
            placeholder=placeholder,
            max_values=max_values,
            channel_types=channel_types,
        )
        self._selects.append(ActionRow([select]))
        return select

    def add_string_select(
        self,
        key: str,
        options: list[SelectOption],
        *,
        placeholder: Any = MISSING,
        max_values: Any = MISSING,
    ) -> StringSelect:
        """Adds a string select whose selection is stored under ``menu.values[key]``."""
        select = StringSelect(
            custom_id=f"sel:{key}",
            options=options,
            placeholder=placeholder,
            max_values=max_values,
        )
        self._selects.append(select)
        return select

    def build(self) -> list[Component]:
        """Builds the Components V2 layout for the current state of the menu."""
        content: list[Component] = []
        if self.title:
            content.append(TextDisplay(f"# {self.title}"))
        if self.description:
            content.append(TextDisplay(self.description))
    
        content.extend(self._selects)
        if self._buttons: 
            content.append(ActionRow(self._buttons))
        if not content:
            return []
        kwargs = {} if self.color is None else {"accent_color": self.color}
        return [Container(content, **kwargs)]

    # send/edit/delete, all of these will push an update to Discord

    async def send(self, interaction: Interaction) -> None:
        """Sends the menu as the interaction's response."""
        self.action = None
        await interaction.send(components=self.build())
        self.message_id = (await interaction.original_message()).id

    async def edit(self, interaction: Interaction) -> None:
        """Edits the menu message.

        Must use a previously used interaction.
        """
        self.action = None
        msg = await interaction.edit_original_message(components=self.build())
        self.message_id = msg.id

    async def delete(self, interaction: Interaction) -> None:
        """Deletes the menu message."""
        await interaction.delete_original_message()

    # shared callback + wait

    def _matches(self, interaction: Interaction) -> bool:
        """Check used to funnel only this menu's interactions to the callback."""
        return (
            interaction.message is not None
            and self.message_id is not None
            and interaction.message.id == self.message_id
            and interaction.user is not None
            and interaction.user.id == self.user
            and interaction.type is nextcord.InteractionType.component
            and interaction.data is not None
            and "custom_id" in interaction.data
        )

    async def _on_interaction(self, interaction: Interaction) -> None:
        """The ONE callback shared by every component in the menu.

        It dispatches on the ``custom_id`` of whoever "called" it:
        """
        # Must acknowledge every interaction in within 3 seconds
        await interaction.response.defer()

        data = interaction.data or {}
        custom_id: str = data.get("custom_id", "")
        if custom_id.startswith("sel:"):
            # Selects arrive as interaction.data["values"]: a list of id strings.
            # Usages will need to extract the id from the list
            self.values[custom_id[4:]] = data.get("values", [])
        elif custom_id.startswith("btn:"):
            # Handles all buttons including cancel and continue
            self.action = custom_id[4:]
            self._resolve()

    def _resolve(self) -> None:
        if self._action_future is not None and not self._action_future.done():
            self._action_future.set_result(True)

    async def _listen(self, client: nextcord.Client) -> None:
        while self._action_future is not None and not self._action_future.done():
            interaction = await client.wait_for(
                "interaction", check=self._matches, timeout=None
            )
            await self._on_interaction(interaction)

    async def wait_for_action(
        self, client: nextcord.Client, timeout: float = 180.0
    ) -> bool:
        """Waits for a button to be pressed.

        Returns True if an action was received, False if it timed out.
        """
        loop = asyncio.get_running_loop()
        self._action_future = loop.create_future()
        listener = asyncio.create_task(self._listen(client))
        try:
            await asyncio.wait_for(self._action_future, timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listener

