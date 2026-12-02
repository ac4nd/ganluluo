from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="GL_", extra="ignore")

    env: str = "dev"
    database_url: str = "sqlite+aiosqlite:///./dev.db"
    jwt_secret: str = "dev-secret-change-me-32bytes-min"
    jwt_alg: str = "HS256"
    access_ttl_min: int = 15
    refresh_ttl_days: int = 7
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    admin_email: str = ""
    # MinIO 对象存储：四项齐全启用 MinioMediaStore，否则离线降级 FakeMediaStore
    minio_endpoint: str = ""
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_bucket: str = ""
    minio_secure: bool = False  # GL_MINIO_SECURE：MinIO 是否走 TLS（https）
    # 微信小程序一键登录（M8）：两项齐全走真实 jscode2session；
    # 未配置时 dev 降级确定性 mock（openid=wxmock_+sha256(code)[:24]），prod 拒绝 503
    wechat_appid: str = ""
    wechat_secret: str = ""
    # Overpass 路网抓取（M9 形状路线）：逗号分隔镜像列表，顺序即 failover 顺序
    # （实测 mail.ru 直连最稳放最前）；UA 需可识别（通用 UA 被主站 406 拒绝）
    overpass_urls: str = ("https://maps.mail.ru/osm/tools/overpass/api/interpreter,"
                          "https://overpass-api.de/api/interpreter")
    overpass_user_agent: str = "ganluluo-roadnet/0.1"
    overpass_contact: str = ""
    # 实测：经系统代理访问 Overpass 会把可用镜像拖到 504，默认直连不走系统代理
    overpass_trust_env: bool = False
    # Overpass 路网磁盘缓存目录（cache/roadnet/ 已入 .gitignore）
    roadnet_cache_dir: str = "./cache/roadnet"

    @property
    def overpass_base_urls(self) -> list[str]:
        """逗号分隔的镜像配置 → 去空白去空项的镜像列表。"""
        return [url.strip() for url in self.overpass_urls.split(",") if url.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
