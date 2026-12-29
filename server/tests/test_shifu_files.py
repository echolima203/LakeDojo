import base64

from .fake_claude import say
from .test_shifu import answer, ask, set_up, shop  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 50
PDF = b"%PDF-1.7 made up"


def attach(client, name, content):
    return client.post("/api/shifu/files", params={"name": name}, content=content)


def test_files_go_with_the_question_and_stay_in_the_chat(shop, claude):  # noqa: F811
    ids = [
        attach(shop, name, content).json()["id"]
        for name, content in (("a.pdf", PDF), ("photo.txt", PNG), ("app.log", "é failed".encode()))
    ]
    claude.script = [[say("I see three files.")], [say("Yes.")]]
    chat, _ = answer(shop, "What is this?", files=ids)
    content = claude.requests[-1]["messages"][-1]["content"]
    assert [part["type"] for part in content] == ["document", "image", "document", "text"]
    assert content[0]["title"] == "a.pdf" and content[0]["source"]["media_type"] == "application/pdf"
    assert base64.b64decode(content[1]["source"]["data"]) == PNG
    assert content[2]["source"] == {"type": "text", "media_type": "text/plain", "data": "é failed"}
    assert content[3]["text"].endswith("What is this?")
    # The next question sends them again, but the chat itself doesn't hold a copy.
    answer(shop, "Sure?", chat_id=chat)
    assert claude.requests[-1]["messages"][0]["content"][:3] == content[:3]
    saved = shop.get(f"/api/shifu/chats/{chat}").json()["questions"]
    assert [file["name"] for file in saved[0]["files"]] == ["a.pdf", "photo.txt", "app.log"]
    assert saved[1]["files"] == []

    picture, pdf = (shop.get(f"/api/shifu/files/{ids[i]}") for i in (1, 0))
    assert picture.headers["content-type"] == "image/png" and picture.content == PNG
    assert pdf.headers["content-disposition"] == "attachment"
    # A file that was sent goes with the chat, not on its own.
    shop.delete(f"/api/shifu/files/{ids[0]}")
    assert shop.get(f"/api/shifu/files/{ids[0]}").status_code == 200
    shop.delete(f"/api/shifu/chats/{chat}")
    assert shop.get(f"/api/shifu/files/{ids[0]}").status_code == 404


def test_what_can_be_attached(shop, claude):  # noqa: F811
    assert "Save this file as a PDF" in attach(shop, "a.docx", b"PK\x03\x04\xff\x00").text
    assert attach(shop, "big.txt", b"a" * 500_001).status_code == 413
    assert attach(shop, "big.pdf", PDF * 1_000_000).status_code == 413
    assert attach(shop, "a/b.txt", b"a").status_code == 422
    # The rows of a table follow the setting about values.
    assert "Make a table" in attach(shop, "a.CSV", b"a,b\n1,2").text
    set_up(shop, share_values=True)
    assert attach(shop, "a.csv", b"a,b\n1,2").status_code == 201
    many = [attach(shop, f"{n}.txt", b"a").json()["id"] for n in range(6)]
    assert ask(shop, "Six?", files=many).status_code == 422


def test_files_are_private(shop, person, claude):  # noqa: F811
    file_id = attach(shop, "a.txt", b"secret plan").json()["id"]
    vi = person("vi", "viewer")
    assert vi.get(f"/api/shifu/files/{file_id}").status_code == 404
    vi.delete(f"/api/shifu/files/{file_id}")
    assert ask(vi, "Read it", files=[file_id]).status_code == 422
    assert vi.get("/api/shifu/chats").json() == [] and claude.requests == []
    assert shop.get(f"/api/shifu/files/{file_id}").status_code == 200
    # One file can't be in two questions.
    claude.script = [[say("Fine.")]]
    answer(shop, "Read it", files=[file_id])
    assert ask(shop, "Again", files=[file_id]).status_code == 422


def test_an_admin_can_turn_files_off(shop, claude):  # noqa: F811
    file_id = attach(shop, "a.txt", b"a").json()["id"]
    set_up(shop, files=False)
    assert shop.get("/api/shifu/status").json()["files"] is False
    assert attach(shop, "a.txt", b"a").status_code == 403
    assert ask(shop, "Read it", files=[file_id]).status_code == 403


def test_a_broken_file_does_not_break_the_chat(shop, claude):  # noqa: F811
    file_id = attach(shop, "locked.pdf", PDF).json()["id"]
    claude.script = [400, [say("Go on.")]]
    chat, events = answer(shop, "Read it", files=[file_id])
    assert "password" in next(e for e in events if e["type"] == "error")["text"]
    _, events = answer(shop, "Without it then", chat_id=chat)
    assert events[-1]["status"] == "done"
    assert "can't be read" in claude.requests[-1]["messages"][0]["content"]
