"""项目唯一配置入口。

所有模块统一从这里读取配置：
- neo4j_tools / tests 用 `from config import config`
- backend（API 层）用 `from config import settings`

两者是同一个 Settings 实例的两个别名，字段全部合并在此，避免多处维护。
.env 从项目根目录加载；无论从哪个子目录启动都能读到。
"""
import os
from dotenv import load_dotenv

_ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(_ROOT, ".env"))
load_dotenv()


class Settings:
    # ---------- 大模型 ----------
    DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY")
    QWEN_MODEL_NAME = os.getenv("QWEN_MODEL_NAME", "qwen-plus")
    QWEN_TEMPERATURE = float(os.getenv("QWEN_TEMPERATURE", "0.3"))

    # ---------- Neo4j ----------
    # 兼容 .env 中的两种写法：NEO4J_URI 或 NEO4J_URL
    NEO4J_URI = os.getenv("NEO4J_URI") or os.getenv("NEO4J_URL") or "bolt://localhost:7687"
    NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
    NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "123456")
    NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")

    # ---------- MySQL（预留） ----------
    MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
    MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
    MYSQL_USER = os.getenv("MYSQL_USER", "root")
    MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "123456")
    MYSQL_DB = os.getenv("MYSQL_DB", "agent_db")

    # ---------- API：缓存 ----------
    REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    CACHE_TTL = int(os.getenv("CACHE_TTL", "600"))       # 缓存 10 分钟
    CACHE_ENABLED = os.getenv("CACHE_ENABLED", "1") == "1"

    # ---------- API：会话历史 ----------
    HISTORY_FILE = os.path.join(_ROOT, "backend", "history.json")
    HISTORY_MAX = int(os.getenv("HISTORY_MAX", "50"))

    # ---------- API：流式输出 ----------
    STREAM_CHUNK_DELAY = float(os.getenv("STREAM_CHUNK_DELAY", "0.012"))

    # ---------- API：Agent 引擎 ----------
    # pipeline（原四角色）/ langgraph（状态图编排）
    AGENT_ENGINE = os.getenv("AGENT_ENGINE", "langgraph")

    # ---------- API：JWT 鉴权 ----------
    # AUTH_ENABLED=0 可整体关闭鉴权，便于本地演示/压测平滑升级
    AUTH_ENABLED = os.getenv("AUTH_ENABLED", "1") == "1"
    JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-change-me-in-production")
    JWT_ALGORITHM = "HS256"
    JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "720"))
    # 演示账号：密码用 pbkdf2 哈希存储，不落明文（demo123）
    AUTH_USERNAME = os.getenv("AUTH_USERNAME", "demo")
    AUTH_PASSWORD_SALT = os.getenv("AUTH_PASSWORD_SALT", "sDOtQWrsSPOK/B61kk+nsg==")
    AUTH_PASSWORD_HASH = os.getenv("AUTH_PASSWORD_HASH", "z+Yfd62jo7ebiftd9AepsoXu4a+pZllDlYvIHDT+qsg=")


# 两个别名指向同一实例：config 供 neo4j_tools/tests，settings 供 backend
settings = Settings()
config = settings
