from pathlib import Path
import time

from quant_trader.monitoring.runtime_log import LOG_DIR
from .config import DEFAULT_CONFIG, build_service, load_settings
from .orders import sample_notification
from .service import WorkerAlreadyRunning
from .store import Store


def run(args):
    service = None
    try:
        settings = load_settings(Path(args.notification_config) if args.notification_config else DEFAULT_CONFIG)
        if settings is None:
            print("通知未启用：请按 docs/runbooks/notifications.md 配置；未发送任何消息。")
            return 2
        store = Store(settings.database)
        event_id = None
        if not args.notify_status:
            service = build_service(settings)
            try:
                service.start()
            except WorkerAlreadyRunning:
                print("已有通知发送器在运行，将由它处理队列。")
            if args.notify_test:
                notification = sample_notification(args.sample_id, settings.ttl)
                event_id = notification.event_id
                created = service.publish(notification)
                print(f"测试编号 #{notification.short_id}；{'新建' if created else '已存在或写入失败'}")
            deadline = time.monotonic() + args.wait
            while time.monotonic() < deadline:
                rows = store.rows(event_id)
                if not any(row["status"] == "pending" for row in rows):
                    break
                time.sleep(0.2)
            service.close()
        rows = store.rows(event_id)
        print(f"日志：{LOG_DIR / 'runtime.log'}\n账本：{settings.database}")
        for row in rows[:30]:
            print(f"#{row['event_id'][:12]} {row['channel']} {row['status']} "
                  f"attempts={row['attempts']} error={row['error'] or '-'}")
        print("accepted 仅表示推送服务接受请求；请查看手机或手表的实际提醒。")
        if args.notify_status:
            return 0
        return 0 if rows and all(row["status"] == "accepted" for row in rows) else 1
    except ValueError as exc:
        print(f"配置错误：{exc}")
        return 2
    except Exception as exc:
        print(f"通知命令失败：{type(exc).__name__}；检查本地配置、依赖和日志。")
        return 2
    finally:
        if service is not None:
            service.close()
