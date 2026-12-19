from sim.types import ClientReadReq, ClientWriteReq


class RaftNode:
    def __init__(self, node_id, peers, disk, send_rpc, reply_client, *, rng, now=0,
                 election_timeout_range=(15, 30), heartbeat_interval=4,
                 snapshot_threshold=64, snapshot_chunk_bytes=256):
        self.send_rpc = send_rpc        # send_rpc(dst, msg)
        self.reply_client = reply_client  # reply_client(resp)
        raise NotImplementedError

    def on_tick(self, now: int) -> None:
        raise NotImplementedError

    def on_rpc(self, src: str, msg) -> None:
        raise NotImplementedError

    def on_client_write(self, req: ClientWriteReq) -> None:
        raise NotImplementedError

    def on_client_read(self, req: ClientReadReq) -> None:
        raise NotImplementedError

    def debug_state(self) -> dict:
        """Return role, current_term, commit_index, last_applied and last_log_index."""
        raise NotImplementedError
