from .config import DEFAULT_CONFIG, build_service, load_settings
from .orders import OrderNotifications


def start_notifications(main_engine, config_path=DEFAULT_CONFIG):
    service = None
    try:
        settings = load_settings(config_path)
        if settings is None:
            main_engine.write_log("通知未启用：未配置通知或 enabled=false", "NOTIFICATIONS")
            return None
        service = build_service(settings)
        service.start()
        orders = OrderNotifications(service, settings.account, ttl=settings.ttl)
        orders.attach(main_engine.event_engine)
        main_engine.write_log("模拟订单通知已启用：Pushover", "NOTIFICATIONS")
        return orders, service
    except Exception as exc:
        if service is not None:
            service.close()
        message = f"通知未启用：{type(exc).__name__}；检查配置、依赖与通知进程"
        main_engine.write_log(message, "NOTIFICATIONS")
        print(message)
        return None
