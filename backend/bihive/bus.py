"""Azure Service Bus transport. Messages hold only a job ID."""

from datetime import timedelta
from functools import lru_cache

from .config import get_settings
from .db import utcnow


@lru_cache
def _client():
    from azure.identity import DefaultAzureCredential
    from azure.servicebus import ServiceBusClient

    return ServiceBusClient(get_settings().service_bus_namespace, DefaultAzureCredential())


def send(job_ids: list[str], delay_seconds: int = 0) -> None:
    from azure.servicebus import ServiceBusMessage

    when = utcnow() + timedelta(seconds=delay_seconds) if delay_seconds else None
    with _client().get_queue_sender(get_settings().service_bus_queue) as sender:
        for job_id in job_ids:
            sender.send_messages(ServiceBusMessage(job_id, message_id=None if delay_seconds else job_id, scheduled_enqueue_time_utc=when))


def receive(handle, stop) -> None:
    """Runs jobs until `stop` is set. The job table decides whether a job may run, so repeats are harmless."""
    from azure.servicebus import AutoLockRenewer

    renewer = AutoLockRenewer(max_lock_renewal_duration=1800)
    with _client().get_queue_receiver(get_settings().service_bus_queue, max_wait_time=5) as receiver:
        while not stop.is_set():
            for message in receiver.receive_messages(max_message_count=1, max_wait_time=5):
                renewer.register(receiver, message)
                handle(str(message))
                receiver.complete_message(message)
