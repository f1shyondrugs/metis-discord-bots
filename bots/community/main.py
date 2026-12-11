import os
import sys
import discord
from discord.ext import commands
from discord import app_commands
import asyncio
import logging
import json
import shutil
import datetime
from dotenv import load_dotenv
import traceback

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger('metis_bot')

# Run from this bot's directory so relative data/ paths work under systemd
os.chdir(os.path.dirname(os.path.abspath(__file__)))

# Load environment variables
load_dotenv()
TOKEN = (os.getenv('DISCORD_TOKEN') or '').strip()
if not TOKEN or 'your_' in TOKEN:
    logger.error("DISCORD_TOKEN missing – fill bots/community/.env")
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

# Define intents
intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True
intents.invites = True

# Create bot instance
class MetisBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix='!',  # Fallback prefix (not used for slash commands)
            intents=intents,
            activity=discord.Activity(type=discord.ActivityType.watching, name=os.getenv("BOT_STATUS_TEXT") or "Metis"),
            status=discord.Status.online
        )
        self.initial_extensions = [
            'cogs.economy',
            'cogs.fun',
            'cogs.leveling',
            'cogs.jobs',
            'cogs.admin',
            'cogs.help',
            'cogs.shop',
            'cogs.giveaway',
            'cogs.invites',
            'cogs.welcome',
            'cogs.github_feed',
            'cogs.github_link',
        ]
        
    async def setup_hook(self):
        # Seed runtime data from tracked defaults before cogs touch data/
        seed_runtime_data()

        # Load extensions
        for extension in self.initial_extensions:
            try:
                await self.load_extension(extension)
                logger.info(f"Loaded extension: {extension}")
            except Exception as e:
                logger.error(f"Failed to load extension {extension}: {e}")
                traceback.print_exc()
        
        # Sync commands for the specific guild
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info("Synced commands to guild")
        else:
            logger.warning("GUILD_ID not set – syncing commands globally (can take up to an hour)")
            await self.tree.sync()
            
    async def on_ready(self):
        logger.info(f"{self.user} is connected to Discord!")
        logger.info(f"Connected to {len(self.guilds)} guild(s)")
        
        # Create necessary directories if they don't exist
        os.makedirs("data", exist_ok=True)
        
        # Initialize database files if they don't exist
        self.initialize_data_files()
            
    def initialize_data_files(self):
        # Initialize economy data
        if not os.path.exists("data/economy.json"):
            with open("data/economy.json", "w") as f:
                json.dump({}, f)
            logger.info("Created economy.json")
            
        # Initialize leveling data
        if not os.path.exists("data/levels.json"):
            with open("data/levels.json", "w") as f:
                json.dump({}, f)
            logger.info("Created levels.json")
            
        # jobs.json / colors.json are seeded from data/defaults/ in setup_hook
        seed_runtime_data()
            
        # Initialize giveaways data
        if not os.path.exists("data/giveaways.json"):
            with open("data/giveaways.json", "w") as f:
                json.dump({}, f)
            logger.info("Created giveaways.json")

def seed_runtime_data():
    """Create untracked runtime files (data/*.json) from tracked data/defaults/*.json."""
    os.makedirs("data", exist_ok=True)
    defaults_dir = os.path.join("data", "defaults")
    if not os.path.isdir(defaults_dir):
        return
    for name in sorted(os.listdir(defaults_dir)):
        target = os.path.join("data", name)
        if name.endswith(".json") and not os.path.exists(target):
            shutil.copyfile(os.path.join(defaults_dir, name), target)
            logger.info(f"Created data/{name} from defaults")

# Run the bot
async def main():
    bot = MetisBot()
    try:
        await bot.start(TOKEN)
    except KeyboardInterrupt:
        await bot.close()

if __name__ == "__main__":
    asyncio.run(main()) 