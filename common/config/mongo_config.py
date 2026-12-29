from dataclasses import dataclass
import os


@dataclass
class MongoConfig:
    mongo_url: str
    db_name: str


mongo_config = MongoConfig(
    mongo_url=os.getenv("MONGO_URL", ""),
    db_name=os.getenv("MONGO_DB_NAME", "parenting_kb"),
)
