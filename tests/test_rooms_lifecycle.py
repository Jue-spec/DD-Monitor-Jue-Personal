from app.services.rooms import CollectLiverInfo


def test_stop_before_start_is_preserved():
    worker = CollectLiverInfo([])
    worker.stop()
    worker.run()
    assert not worker._running


def test_room_list_is_copied_on_update():
    worker = CollectLiverInfo([])
    ids = [1, 2]
    worker.setRoomIDList(ids)
    ids.append(3)
    assert worker.roomIDList == [1, 2]
