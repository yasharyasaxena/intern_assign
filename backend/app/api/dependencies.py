from fastapi import HTTPException, Request


def check_operator_origin(request: Request):
    origin = request.headers.get("origin")
    local_origin = f"{request.url.scheme}://{request.url.netloc}"
    if request.method == "POST" and origin and origin != local_origin:
        raise HTTPException(status_code=403, detail="Workspace actions require a same-origin request")
