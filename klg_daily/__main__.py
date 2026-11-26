import os
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))   # DATABASE_URL, STOCK_DATA_DIR …

from .cli import main
main()
