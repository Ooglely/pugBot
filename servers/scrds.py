"""Commands and listeners for receiving logs from servers via UDP."""
import asyncio
import re
from typing import Tuple

import aiohttp
import nextcord
from nextcord.ext.application_checks import is_owner
from nextcord.ext.commands import Bot, Cog
from rcon.exceptions import WrongPassword
from rcon.source import rcon

UDP_PORT = 8001


# Start UDP Loop/Create SCRDSProtocol
# Reservation created. Received rcon info
# Create SCRDS
# Get sv_logsecret
# Use logaddress_add to forward game server logs to websocket
# Add server to SCRDSProtocol
# Direct datagrams to respective SCRDS based on sv_logsecret at start of each datagram
# SCRDS takes datagram, determines actions to take


class SCRDS:
    def __init__(self, host, port, password, protocol, rename=False, secret=None):
        self.host = host
        self.port = port
        self.password = password
        self.protocol = protocol
        self.rename = rename
        self.secret: str | None = secret
        self.ended = False

    async def rcon(self, command):
        retries = 50
        timeout = 100  # timeout in ms
        max_timeout = 10000  # in ms, 10 seconds
        count = 0
        response = None

        while count < retries:
            count += 1
            try:
                response = await rcon(
                    command=command,
                    host=self.host,
                    port=self.port,
                    passwd=self.password,
                )
                break
            except (ConnectionRefusedError, WrongPassword):
                pass
            await asyncio.sleep(timeout / 1000)  # value converted to seconds
            timeout = min(max_timeout, timeout ** 1.2)

        if not response:
            raise ConnectionRefusedError

        return response

    async def enable_udp(self):
        command = f"logaddress_add {await self._get_own_ip()}:{UDP_PORT}"
        await self.rcon(command)

        secret = await self.get_logsecret()
        if not secret:
            # Value wasn't set
            return

        self.protocol.add_server(self, secret)

    async def get_logsecret(self) -> str | None:
        command = "sv_logsecret"
        response = await self.rcon(command)

        pattern = re.compile("\\\"sv_logsecret\\\" = \\\"(\\d*)\\\"", flags=re.MULTILINE)  # One matching group: the secret value
        match = pattern.search(response)
        if not match:
            # Failed to match for some reason...
            return

        secret = match.groups()[0]

        # Getting the directly from the server is best, but maybe we were already given one
        if secret == "0" and not self.secret:
            # Secret value must be set!
            return

        self.secret = secret if secret else self.secret
        return secret

    def parse_datagram(self, datagram):
        """Determine datagram type and actions to take
        Parses datagrams based on regex
        Datagrams that aren't parsed are ignored without error
        """

        connect_pattern = re.compile(r'(?<=: ")(.+?)<(\d+)><\[U:1:(\d+)]><>" connected, address "(\d{1,3}(?:\.\d{1,3}){3})', flags=re.MULTILINE)  # Groups: Steam Name, Local ID, Steam ID, IP
        entered_pattern = re.compile(r'(?<=: ")(.+?)<(\d+)><\[U:1:(\d+)]><>" entered the game', flags=re.MULTILINE)  # Groups: Steam Name, Local ID, Steam ID
        serveme_ended_pattern = re.compile("(?<=rcon from).* kickall Reservation ended.*", flags=re.MULTILINE)  # Groups: None - Treat as boolean
        if connect_match := connect_pattern.search(datagram):
            print(f"Player '{connect_match.group(1)}' connected from {connect_match.group(4)} (local id {connect_match.group(2)}, Steam ID {connect_match.group(3)})")
        elif self.rename and (entered_match := entered_pattern.search(datagram)):
            # If renaming to RGL enabled, change name to RGL name
            rename_command = f'sm_rename #{entered_match.group(2)} "Thing 1"'
            asyncio.create_task(self.rcon(rename_command))
        elif serveme_ended_pattern.search(datagram):
            print(f'Reservation with secret "{self.secret}" ended')
            self.ended = True
        else:
            print(datagram)

    async def _get_own_ip(self):
        """Get own IP via API"""
        async with aiohttp.ClientSession() as session:
            async with session.get("https://api.ipify.org?format=json") as response:
                response.raise_for_status()
                data = await response.json()
        return data["ip"]


class SCRDSProtocol(asyncio.DatagramProtocol):
    def __init__(self):
        self.servers = dict()

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        """Handle each received datagram
        Find log secret at start of datagram and use to find appropriate SCRDS
        If log secret not in servers then the datagram is dropped
        Pass datagram to found SCRDS via parse_datagram method
        """

        data_str = data.decode("utf-8", "replace")[5:]
        first_l = data_str.find("L ")
        if first_l == -1 or first_l > 100:
            # Failed to find a secret or its suspiciously long
            return

        server = data_str[:first_l]
        if server not in self.servers:
            # Don't take candy from strangers
            print("Invalid datagram received: Unknown secret")
            return

        self.servers[server].parse_datagram(data_str)

    def add_server(self, server: SCRDS, logSecret: str):
        """Add a new SCRDS to the protocol with the log secret as the key"""
        self.servers[logSecret] = server

    def remove_server(self, logSecret: str):
        """Remove a SCRDS given its secret"""
        self.servers.pop(logSecret, None)


class ServerLogsCog(Cog):
    """Cog that streams Source server logs over UDP and exposes owner-only commands."""

    def __init__(self, bot: nextcord.Client):
        self.bot = bot
        self.transport = None
        self.protocol = None
        self.scrds: dict[int, SCRDS] = {}
        self.manual_scrds: list[SCRDS] = []

    async def ensure_udp(self) -> None:
        """Create the UDP datagram endpoint if it hasn't been created yet."""
        if self.protocol is not None:
            return
        loop = asyncio.get_running_loop()
        self.transport, self.protocol = await loop.create_datagram_endpoint(
            lambda: SCRDSProtocol(), local_addr=("0.0.0.0", UDP_PORT)
        )

    async def create_scrds(
        self, reservation_id: int, host: str, port: str, password: str, rename=False, secret: str = None
    ) -> SCRDS | None:
        """Create a SCRDS for a reservation and start streaming its logs.

        Returns the SCRDS on success, or None if no log secret was obtained.
        """
        await self.ensure_udp()
        scrds = SCRDS(host, port, password, self.protocol, rename, secret)
        await scrds.enable_udp()
        if not scrds.secret:
            # No secret obtained, so no server was registered with the protocol
            return None
        self.scrds[reservation_id] = scrds
        return scrds

    async def remove_scrds(self, reservation_id: int) -> None:
        """Remove a SCRDS for a reservation, cleaning up the protocol registry."""
        scrds = self.scrds.pop(reservation_id, None)
        if scrds is not None and scrds.secret is not None:
            self.protocol.remove_server(scrds.secret)

    @nextcord.slash_command()  # pylint: disable=no-member
    async def logs(self, interaction: nextcord.Interaction):
        """Never gets called, just a placeholder for the subcommand."""

    @logs.subcommand("add", "Add a server's RCON connect info")
    @is_owner()
    async def add(self, interaction: nextcord.Interaction, rcon_str: str):
        pattern = re.compile("(?<=rcon_address )(.*):(.*); rcon_password \\\"(.*)\\\"", flags=re.MULTILINE)

        match = pattern.search(rcon_str)
        if not match:
            return "Failed to parse valid rcon info!"

        host, port, password = match.groups()
        print(host, port, password)

        await self.ensure_udp()
        new_server = SCRDS(host, port, password, self.protocol)
        await new_server.enable_udp()
        self.manual_scrds.append(new_server)

        await interaction.send("Added a new SCRDS server to receive messages from")

    @logs.subcommand("start", "Start UDP listener")
    @is_owner()
    async def start(self, interaction: nextcord.Interaction):
        print("Creating UDP listener")
        await self.ensure_udp()

        await interaction.send("Opened up a port to listen for server logs")

