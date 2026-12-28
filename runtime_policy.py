"""Persisted global inference settings; never modifies GPU clocks or drivers."""
MODES=("maximum","balanced","background")
GIB=1024**3

def init(c):
    c.execute("create table if not exists inference_settings(id integer primary key check(id=1),mode text not null)")
    c.execute("insert or ignore into inference_settings(id,mode) values(1,'balanced')")

def get(api):
    mode=api.one("select mode from inference_settings where id=1")["mode"]
    return {"mode":mode,"gpu_queue":1,"reserve_bytes":(1 if mode=="maximum" else 4 if mode=="background" else 3)*GIB,
            "max_image_pixels":768*768 if mode=="background" else 1572864}

def save(api,data):
    if data.get("mode") not in MODES:raise ValueError("Invalid performance mode")
    api.execute("update inference_settings set mode=? where id=1",(data["mode"],))
    return get(api)
