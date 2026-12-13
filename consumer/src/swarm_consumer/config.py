from pydantic_settings import BaseSettings, SettingsConfigDict


class ConsumerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    rabbitmq_url: str = "amqp://swarm:swarm_secret@localhost:5672/"
    mongodb_url: str = "mongodb://localhost:27017/trading_swarm"
    docker_host: str = "unix:///var/run/docker.sock"
    worker_image: str = "trading-swarm-worker:latest"
    worker_timeout_sec: int = 5
    compile_timeout_sec: int = 30
    worker_cpu: float = 0.5
    worker_memory: str = "512m"
    worker_pids_limit: int = 64
    worker_scratch_volume: str = "hypertick_worker_scratch"
    worker_scratch_dir: str = "/tmp/swarm_workers"
    consumer_instance_id: str = ""
    rabbitmq_prefetch: int = 1
    data_dir: str = "/data"
