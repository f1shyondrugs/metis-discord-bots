import os
import sys
import asyncio
import logging
import discord
from discord.ext import commands
from dotenv import load_dotenv

from utils.logger import setup_logger

# Run from this bot's directory so relative data/ and logs/ paths work under systemd
os.chdir(os.path.dirname(os.path.abspath(__file__)))

# Load environment variables
load_dotenv()

# Set up logging
logger = setup_logger()

TOKEN = (os.getenv('DISCORD_TOKEN') or '').strip()
if not TOKEN or 'your_' in TOKEN:
    logger.error("DISCORD_TOKEN missing – fill bots/moderation/.env")
    sys.exit(0)  # exit 0 so systemd Restart=on-failure does not loop


def _int_env(name):
    """Parse an integer ID from the environment; None if empty/placeholder."""
    value = (os.getenv(name) or '').strip()
    try:
        return int(value)
    except ValueError:
        if value:
            logger.warning(f"{name} is not a valid integer ID: {value!r}")
        return None


GUILD_ID = _int_env('GUILD_ID')
LOG_CHANNEL_ID = _int_env('LOG_CHANNEL_ID')

# Set up intents
intents = discord.Intents.default()
intents.members = True  # Needed for moderation commands
intents.presences = True  # Needed for status information

class MetisBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix="!",  # Prefix won't be used with slash commands
            intents=intents,
            help_command=None,  # Disable default help command
        )
        self.log_channel = None

    async def setup_hook(self):
        # Load cogs
        await self.load_extension("cogs.moderation")
        logger.info("Loaded moderation cog")
        
        await self.load_extension("cogs.tickets")
        logger.info("Loaded tickets cog")

        if os.getenv("MIGRATION_ENABLED", "false").lower() == "true":
            await self.load_extension("cogs.migration")
            logger.info("Loaded migration cog")
        
        # Sync commands with guild
        if GUILD_ID:
            self.tree.copy_global_to(guild=discord.Object(id=GUILD_ID))
            await self.tree.sync(guild=discord.Object(id=GUILD_ID))
            logger.info(f"Synced slash commands to guild: {GUILD_ID}")
        else:
            logger.warning("GUILD_ID not set – syncing slash commands globally")
            await self.tree.sync()

    async def on_ready(self):
        logger.info(f"Logged in as {self.user.name} | {self.user.id}")
        await self.change_presence(activity=discord.Activity(
            type=discord.ActivityType.watching, 
            name="Metis | github.com/f1shyondrugs/metis"
        ))
        
        # Set up log channel
        self.log_channel = self.get_channel(LOG_CHANNEL_ID) if LOG_CHANNEL_ID else None
        if not self.log_channel:
            logger.error(f"Could not find log channel with ID: {LOG_CHANNEL_ID}")
        else:
            logger.info(f"Log channel set to: {self.log_channel.name}")

async def main():
    bot = MetisBot()
    async with bot:
        await bot.start(TOKEN)

if __name__ == "__main__":
    asyncio.run(main()) 