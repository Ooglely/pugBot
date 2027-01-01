"""Lists a server's pugs on tf2esports.com."""
import asyncio
import logging

import aiohttp
import nextcord
from nextcord.ext import application_checks, commands, tasks

from database import BotCollection
from pug.pug import PugRunningCog
from util import guild_config_check

LISTING_URL = "https://tf2esports.com/api/leaderboard/pug-queues"
FORMATS = {12: "6v6", 18: "Highlander"}

category_db = BotCollection("guilds", "categories")
config_db = BotCollection("guilds", "config")


def build_listing(
    guild: nextcord.Guild, name: str, category: dict, invite: str
) -> dict | None:
    """Count the players in a pug category, or None if a channel is missing."""
    members = {}
    for key in ("add_up", "next_pug", "red_team", "blu_team"):
        channel = guild.get_channel(category[key])
        if not isinstance(channel, nextcord.VoiceChannel):
            return None
        members[key] = len([m for m in channel.members if not m.bot])
    size = len(category.get("players", []))
    live = members["red_team"] > 0 and members["blu_team"] > 0
    return {
        "id": str(category["add_up"]),
        "name": f"{guild.name}: {name}",
        "url": invite,
        "region": "NA",
        "format": FORMATS.get(size),
        "queued": members["add_up"] + members["next_pug"],
        "capacity": size or None,
        "games": [{"map": None}] if live else [],
    }


class PugListingCog(commands.Cog):
    """Cog to opt in to the tf2esports.com pug list and keep it updated"""

    def __init__(self, bot: nextcord.Client):
        self.bot = bot

    @guild_config_check()
    @application_checks.has_permissions(manage_guild=True)
    @PugRunningCog.pug.subcommand(  # pylint: disable=no-member
        name="listing", description="List this server's pugs on tf2esports.com."
    )
    async def listing(
        self,
        interaction: nextcord.Interaction,
        enabled: bool = nextcord.SlashOption(
            name="enabled", description="Whether to list this server.", required=True
        ),
    ):
        """Turn the listing on or off for the server."""
        if interaction.guild is None:
            return
        await interaction.response.defer()
        search = {"guild": interaction.guild.id}
        if not enabled:
            await config_db.update_item(search, {"$unset": {"listing": ""}})
            await interaction.send("This server is no longer listed.")
            return
        try:
            result = await category_db.find_item({"_id": interaction.guild.id})
            category = next(iter(result["categories"].values()))
        except (LookupError, StopIteration):
            await interaction.send("Please run /pug category add first.")
            return
        channel = interaction.guild.get_channel(category["add_up"])
        try:
            if channel is None:
                raise LookupError
            invite = await channel.create_invite(unique=False)
        except (LookupError, nextcord.HTTPException):
            await interaction.send("I couldn't create an invite to the add up channel.")
            return
        await config_db.update_item(search, {"$set": {"listing": invite.url}})
        await interaction.send(
            "This server's pugs will show on tf2esports.com once approved there."
        )

    @tasks.loop(minutes=1)
    async def push(self) -> None:
        """Send the player counts of every listed server."""
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        ) as session:
            async for config in config_db.database.find({"listing": {"$exists": True}}):
                guild = self.bot.get_guild(config["guild"])
                if guild is None:
                    continue
                try:
                    result = await category_db.find_item({"_id": guild.id})
                except LookupError:
                    continue
                for name, category in result["categories"].items():
                    data = build_listing(guild, name, category, config["listing"])
                    if data is None:
                        continue
                    try:
                        async with session.post(LISTING_URL, json=data) as resp:
                            resp.raise_for_status()
                    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                        logging.warning("tf2esports.com listing failed: %s", err)
