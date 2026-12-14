a = Analysis(["run.py"], datas=[("templates", "templates"), ("static", "static")])
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas,
    name="RAM-Price-Monitor", console=True, upx=False,
)
