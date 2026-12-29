PASSWORD = "correct horse battery"


def account(name, **extra):
    return {"email": f"{name}@example.com", "name": name.title(), "password": PASSWORD, **extra}


def sign_in(client, name, password=PASSWORD):
    return client.post("/api/login", json={"email": f"{name}@example.com", "password": password})
