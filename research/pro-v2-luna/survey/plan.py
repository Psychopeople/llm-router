"""Frozen survey05 settings. All task indices are zero-based."""
RUN="survey05n"
ARMS=("mom","task","classifier","stage","dual","catalog","saving","complexity","alias","table","adaptive")
LEVELS=("low","medium","high")
JEV=("classifier","dual","saving","complexity")
QUEUES = {
    0: [4, 1, 16, 5, 24, 37, 42, 46, 13, 29, 41, 45],
    1: [3, 6, 14, 23, 26, 31, 35, 44, 15, 49, 8, 9, 22, 36, 11, 12, 19, 27, 30, 20],
    2: [0, 7, 17, 28, 43, 48, 25, 10, 38],
    3: [], # frozen Open-Jev inference server
    4: [2, 18, 21, 33, 40, 47, 39, 32, 34],
}
WORKERS=(0,1,2,4)
assert sorted(sum(QUEUES.values(),[]))==list(range(50))
WORKER_SHA="97a732cf784afd9308a16ec03d0315348967d1f9ccab12988b07cb3b6588bdb0"
TEMPLATE_SHA="7275afa9920a6fb1b9ec66ab74cee44121db9b0276bb9fa90f5ec0597e523a45"
CASES_SHA="66d8f7ab10f573410339a44cebd0ba0d25b8bb46b2b9d6093d83c288c6dcb9b1"
PINS_SHA="a5c9da294f72886c4b04d18f4f7c6b2825034d6f10b7432f7f240a52963ba04d"
ROUTER_SHA="00ef24743e959204b80337e6ee86a232b937bc7db1422a4b3c30d0225ddb72a1"
PRIOR_SHA="0df32a8d7307b20ed8b6246565ecc9652d0383d22ef94d2fb7afd7b01d4dd0f1"
