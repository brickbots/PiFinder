"""Repairs of known damage in the kept files of a migrated card (ADR 0040).

The published PiFinder 2.6.0 and 2.6.3 images have bit flips in one 4 KiB
block of two POSS images. The CDN has the good files, and the pack has
their bytes. Every card that was flashed from these images has the same
damage, so the kept files of the two shards do not match the pack.

Each repair gives the file, the sha256 of the damaged file, the offset and
the good bytes of the damaged block, and the sha256 of the good file.
pack_adoption writes the good block before it compares the kept files with
the shards. Standard library only.
"""

from __future__ import annotations

from typing import Dict, NamedTuple, Tuple


class Repair(NamedTuple):
    rel_path: str
    damaged_sha256: str
    offset: int
    block_base64: str
    good_sha256: str


# Per pack name.
REPAIRS: Dict[str, Tuple[Repair, ...]] = {
    "catalog-images": (
        Repair(
            rel_path="3/IC1413_POSS.jpg",
            damaged_sha256="ac2436e5ec58765d2d61965c6c78ca363dea861f50fa65ccb6342f5f18a43e08",
            offset=4096,
            block_base64=(
                "M8zRpbmVjFGS6xluASACR6E4H5Co2DBiMDHQ4/GmkA4JHzHI45pf9WM/eB6jFOheM3MZlEjRlhvC"
                "nDFc9jT5/LkupPs8TLAWJjRiCwXPHIAzx3xUQ+8Q3OR0NKYpAvmAEoDjcBwSP/10m8Fc4Bx0ApmB"
                "uIB79x0o64BLE9sjtTiwLEllAxkdDS8nJbLHOefyphkPl4zkEZ4/lU0M0kM8UoCkxsCEkAIIBzyD"
                "waddSyX17PcMkaySuWZYgEUEnsBwBntT3spEtFb5dpkYAZyeg/xqq6EMFJIx2pCv7z5WIIHIwaFU"
                "Bsjnkk880pLthuT6Y561Yge0Czi6hmlLR/umjcKFkyOTwcjAPA9faqpcYYkcnjgU9du0bTnPTHGP"
                "/r1q6N4k1XQIL1NNvJbeK5i8qURtjI9fY81kFsbi3BPGCc5NBQ5PPbrg1LDE9wzAMqr95i33VHuf"
                "x/zmnzPtLqm7y9oA3fKSPU/59qrttBw24ZPJ/H/9dLkkbiQMdSR6UrnCAA5J4P1P86ZgkEjJ5yCP"
                "pTAWOMc47/pTiWbjbkdh7AdvzpzCJUj2sSwHzDGPyNR4BJz94Dkn+dOf5SVLD5f7vOeKYOu7qOnI"
                "6UA4BwOcdR6GhSOcsRzkd+fepVkKl8OwVh64Dc+n4UiqBuJ52nkkduKkkgkhCrPG8ZeNZEDjG4Ho"
                "R7Y5zUWAUBzke/X6fnQeGIP3scDk0jkoPlJ+pxz9P50DC8N27dM/jQSWcYPAJ+tKcgYZQpySOevS"
                "g/3jz2GRyaQjLbcZA5HFLwTgsMDOSBwf8/4UwKcY5AH+elCgcZ+X375p5+YYABHXJPX6n8aYNqjd"
                "8rDPINK4BOB9AoHOaBgkkEgjpyKXcCgHYnJ+XOTSIzId3Qg9emP84pWydx5Geo6Z/wDr03BIPUg+"
                "o71NLPNO5kmmaR2xlmbJ4GB1qa9S2WZzYtcSWw2KJJk2kEjOOCR1Bx7Cq2AuQeDyMDoetNDYGQOp"
                "/iP+fanuz735ILD5lAxkde1IjMu7CRtvUjJUcD1Hp9aOilWw5/hNGUYgCM7Qvqc/WkDbhkk4HU0h"
                "5IIA9Rxx/nrTQQvPOcjBqQ5BHGR7cUh29MHIGMYyR604YABQnO05BGMdaTAbJw2cZ5WpLa5ns7qK"
                "5t5mhnhcNG6feVgeCPSi4uZru7lnuJGlllYtJIx5Yk8k+pzTVHOBjgE85IPp+NPgMJuIjch/IDr5"
                "vl43be+CeAevXvS3RhN1KLZXFu0jeVvIZtueMkDk4/nT4jZfYpw6z/bS6+UysBGBzuyMZznGKg4G"
                "Wf2wOnIppCjhuMDgc4704qBGTh95YAYXHHOfx6fnTCRtwRyOBn09aQ4J45ye56Crcc0aWs0X2WGQ"
                "ybNsrBt8eM/dIOOe+QfaoMqBnBIH5jmmnJYl9wGeTjv2pfm3gHPvn/P1pSu0buM9DngGljySCpAO"
                "Ov8A9amHONo+ozjpT2KYHlknjJUjGKaxOM44OMDrzT0xuDKcY7471r+G9HvNb12HTrOzhuZ5wyJE"
                "zEKMg85BH3evXt3rPvrC60vUbmwu4jHc28hjmQHOGBPfNVlQ5GV7YzmkIwTlR1x605cjIbdlemOO"
                "n/1zRK7zTGSWR5HZsl3JJPvnqaEAVjuw3c4OfypFPU5HyndwTTCdy52nb0BHSpDH83Cg5BOeBV2/"
                "u2vrlZf3h2wxRfOwY/KgXsBxx09PXrVRRhgOOCOg7YpmQxznaByMU5SuYyVJA/uYBP8AnFKRkHLE"
                "9zkVJB9mgvUa5i8+GOTLRbtpdR1GRnFVSDluw7j0BpxcjHJB+vb6UOOM4xkcc09kJAO3bx6UFSGH"
                "zAgegOTSoAV7sevPb3pCfnDqR65AximnAGMYyc560oI8w8ge+Pz+lL8wDc7sHp0x7UrZQjCkd8v6"
                "UhwenU461LFKY87RgFcNg9u/+femDtkD/Pf+VNKfvcg59APzpHI3PtTAxzg0hI2gnP1/GnkMgG4g"
                "fXPNAIGO7E557f56UMQWLccd8ZximcgFiMjjJA60/njrk9Mc0F95IzgAeuDSfOQWViWJI9//AK30"
                "pfTqT0J+ueKsWEdrNqcUd/cPBbM48yZI95Uf7uaquFRyFc47Erg49aXKhhnI56DH881pWwtUI3yy"
                "KnGNkQOfzNew3+keAj8JrWZbgxzkZjmRd0xm43Dbn6d68eu7fTWsGnW9k+0CYILdoMEpg87s44xj"
                "8faoEj086ZO8lxcrf718qIRgoyc7txznPTtVLA2gjA9exz6/59aAMggMMgYApcmNiP4sfypvJYMM"
                "5+n+eKcFAIPHbA7H9aVTkAFsZXvSOw6oQAOBx0pBtyVYj5Tj3pFU7DwuD2BzzWoukzz+HptWM9qI"
                "YJlhMTTASknnKr1I5rK7HJPI74qRsg9VOc46cfnSffwmxeSf6ce1ICO2Tzxn9aapO3gYycEjjnFD"
                "ZxtI5z+dOOY2O7cSOBhvypoO8ZY84PQ9KXaUGGypIzgHt2FNwAuew4ODwKUEbiTgccj19BTSSxyB"
                "0xgDmpAqmMjO05GMjJOf6UwgcHJBxnA59asyxRrbxyfaI5JHBDRgHMeDgZ4wc+xOM1XGdh6Y7k+x"
                "/wDr1PLGYGTfsJKq52sGyCAeo6Hnp1H6VGpz8oJ3Efnj/HmhItyvtYZA/wC+uQMDH1pEQuhYLnJx"
                "knr0pCORlzyPpjjvSdAACGINGcjG1gMdQKQMS5IwSSQTzQXJOQQcZxx2pnQYxkg9uMU4EbhnBOR/"
                "DTj90HjHvz1700uTySCQenf86Q53svP48Ui4A5OSew9e1OV2TkH1Gf8AP4U77xwBnOOAMnn6UHpg"
                "ZJPYHPb/APXSHB2jndj9eadv+QpuIXhsD2/yfzNN3dTtyR1HYUgwW5XPbBpzK25lOQ2eQcZ/zmlA"
                "Gflb+HmpZ4Y4VgEdxFMXQO2zcNhPG05A5GOoJHPWoFZvlCgcZAB5Bpo2jgqOenPNPduTkHcfp/Sl"
                "BbkZxggtzwP85oUsX3EMwUenQdKaVHTPIGff3/lQwIwSAAQSO2KNgyDjGenPHWhW68nHU/5/Km5w"
                "TjntknvQcDjAGO2aejlWDKSCOnPOaahz159fpilVhk5YcDPH8uaGYgnJ9M+/emqTkkrkYx/SpGkM"
                "ioCoG0YBAHAzSE5JBXHTj2oA4wQc5yRj/OKaAQ4O3I3YIPPP4UpZj0b2wDjH+cUoHfuTwDSqrbgy"
                "k5ByCCRg54/lQp3OSW5znOc5NIq5y2flHUdj/kUuPlwuMnrjv/n/ABoJ+X5yQev9acF2/IAMsPX/"
                "AD60qkow2EEdOec9xVhL24S7S7WXbJEd0bIdpXHpiq7s0jM7EsSd5LZ4P1pGd5AsZPAJwM5AzxSb"
                "QQFJBJ49vb/PvQ6hVKbtxzjj/PtScH7wbHUginKu7LZGCM8n+lGCVJzjnj8v/r0sEb3EqRoo3sQq"
                "5bAznuTwOvepZrd7O7ktptm+KUqxQh1yDg4I4I47UyRBGzD7wPdfbuPWmsFO4D5gBye/1oYEHhSV"
                "yOPekPUMMEnod3FIXwvQEAcDH65qa1hjnl2SSxxDax8xyQOBnHA74wKYSuzaqHdn72eT7Y6f/rpI"
                "yd2QmMDI9v8AGrF09s8qNbW8kCLEoYPJuywAywOB1PQdqriQg/Nk4Pf+XvVnTrS1u9Xt7W7u0tLa"
                "WRVkuGUkRr3OBSX8Nva6jcW9tcrdQJKRHMoIEqg8HB9RUB2iTaeUyO3P6dKmtohOzo80MX7tm3TZ"
                "HIGcDGeT0HGOahfYZHCq+wH5cjkjPGfemEA4wM84HFTSmJZiYpWljAA3MMHgD6/5FRgckkAKPzoY"
                "8kgEEYPanuUGwqzE9WzwAfT6e9MPIOcnbwaBIfLOMDqaWPb95hvycsucZ9f5U1Qp4JwemCc+9O2n"
                "kDPPBPp2/CgOUBAHHuB603quckD2ODRg70IyoPUntjrT4mxIXbDcEEEHAyDzx+dNjMQkBkUuARuH"
                "TI9Pb0p8ggVYijSGYgl1aPheTjBzk8ew5/OonBPBO4A8elIqADJzgjv/ACqSNFeUR7woJx5jngdq"
                "siRcRqG5AG7I689vap3uGazjiIOVZj+YXt+FUZpd5Acc859RTSjRxo7q2xs7WORn1xxQV6ZYkjkf"
                "5NNJ+Xjg5xz6+tIQxI7kcdeh+lC42fLxg+tA/wBUrD1POakh8jzYjcB1t94EnlgFgO+Ae/HrTMgk"
                "4GQckEcY/wA/1pknBBycdh6U93BbPGeMDgdqaFGezKR6ULgnCtt9cfypzNycgBvpwMe1KQAQAxLY"
                "+bjAHt/WhMRtnyw4Zf4iRjPQjB6/5xUT8Y+8D3oy23APQ568CkJPDEncOpzyKCDxkFiOw6VK8jzR"
                "IHLMIk2qOuBknr2HJ4qPPzEMdoPp0GeaRmHIU5XPGfpSAHOWU89MjqalEjl8ja2cryo9/UcUxSQQ"
                "3JI74OfzpfusG56Z4IBzz2pSVZAAOBwx9eaUrgg8g4xnigkf3uFPAx+NOQgPuJC47E/pXdR+E9G/"
                "4Vm+uf2/a/2k82w25BJX2HGQcc5xjHeuLhMEUy+cglhwQY9xTqDj8iR/nNVwWCjOdp+9gdB/nFMB"
                "+bIJwvPIpWA3YL7s/wB31/LmljY7sISMjDY4zimjJ5Iwe/Hv/wDWoBAU45c8ZHp/Sg4yAAOPU5+l"
                "Jt6Yw3ODz1pPmHHAycZ/z2/wqRVRklaSXa6jKgj7/PT+ZojIWUSNGrgMCVOcNzyPpT5nEs8sqIkS"
                "s2RHHnaoOTtGc9PrUJDIcHk4yQB2oyQQXzkZxx/nvRkGUEDI69MU/CorL5Z3nkEn+H6flUfJXd78"
                "nPf1qWSR5JJHkkdnc7iznJPfOfWm4bZyew25pu7qRzk4zmppLaeKKOaSFxFJny2OdrAHHB+tRlhw"
                "cAHnGRzSNtC5bk9OnNLgH3ycYA5H+frSu7tw5LbTwc5x/hSybWY4CqG6AZ459+1Nz8q5x0zgf/W+"
                "n60cjgAY+6RjnPqeKbkYKnqf1NAyDkpnPQf5+lGCV3dAepx/n1pu07QQSP8A9dXIJWs5HM1qkgli"
                "KqJlPy7hw68jkdR2qCJlV13J5ihgWXJGR3Ge2amvJLeW/nmtLY21s7lo4N5fy1J4G7qR/hUBA5yA"
                "oIHIH+e9NIKqQ2cngfn/AI/1pSRtBAAB65NGWJ29c8EE/wCFIMbW64BwDS4IUkN64zwf8/40uSoI"
                "LZ9utAIIH3mGMccEf5zSrIQwdCw2nIIP5H69aQqDMVLAnnLZ60o9eF5z6jPbHap7RJ5blIrVXaaX"
                "90iRjcX3cbQOpz0pqxZZkYKrJkt5hxjH8J96jP39p55ycmg57AgHpg9f/r1J5Upt5JVjYxRMoeVV"
                "OFJzgE9icH8vrUl5Faw3KLaXn2hQiEyeWUwxGWGD6Hj3qDJ8w9m6Ac/hSLlhheR3GePy/GgJ1LDA"
                "75FAyoIAAPbNW7u0W3gtmju7e4kni3FIi26I5I2kEDnj3qqgEcil2yQe3YetKdzysw=="
            ),
            good_sha256="485254ed1a352bf09d1988502f01e822c48c9d547434e0da71141ab60ecea71b",
        ),
        Repair(
            rel_path="4/SaM454_POSS.jpg",
            damaged_sha256="519d51e82aa544f70b74a453ddd5027da2c44b1f3408cfdc1a360960e694ab80",
            offset=159744,
            block_base64=(
                "SBv4enPJX+dPPruO3sT2/nTMFFOFBU+vardlpl3qG9bSFpCi7m5AwPU/TmoDhGKFgcnqOfyz9aYx"
                "BIyDzSgKQQCxXHOR/n6VZezuorGO9a1lW0mZo0mZcIzL1AJ71V4zyRt55J9qMkJwcdc89+/FGflz"
                "zSL8w5znrkcAU7bubqCQeAeOfalyNowCCSc56fSmqu4cnIXjPTFDZJLMceu3kGlKgOwbJHQKQelL"
                "tPQYz7Ec5/CnI6gnI+Xofb/OKaQgI25JA5yOv+Pb9aD/AKxiSgCnPpn9KAVwvGD6+ho3fMS+4HOC"
                "T/OnxQy3AlaKOSQRr5kjBSwVR3P4nGah3b5AQcbu7dKlLoY0URbWGdx65JORx9OKZncQAOnP4/j9"
                "KMDeF6D06UmQxwD1BzgcjrQSuTwCCMAE8YzTkHzgEllA4+bHb/8AVQOpLjaMY57ZpjEFucrgdRz/"
                "AJ704lhwAd2PTJpAzdiTgZ5PHp/n6U4FQDuQkEYADYPT6Ug2ggZOR12jOcGm7sA42gjpinnnJxsA"
                "AA57/wD6qady9CAQcdaCuAoyx6HKjtzQpJOF7EDmjb1+UYI79D/nNKnGd+WA4AVuv5U3cCRkEKRw"
                "P88VICNvynB6YOevXP8AKmHK/MwwvTGf8+lCFRtDEYHOc5/T8vyqa6SCC5lFrO80IOElK7c/h2qF"
                "tw4PoSOM96mSSBYHVogXLgqxzwB1GOnOf07VBjaAxySeBkdjStlQQV+c4Bz14/8A1U3o/wArMWHT"
                "Bp0oUD5Wz8vzccA56Z71GTyAenpn8f6075hgHAXj6H8aQH5gCAAef19aUbicEYI4GT9fWlbljgY5"
                "OMD8/wD9dKY3CKxQqrZCsR1wOaYPXHYZXrmpMswUZGcnGfr/APXoPVSFC45OTkmk5CB+CFOOo5/D"
                "8qMblKg9D1PpTMEEY7e3pSnsMMfXJxn8KVMlshipAxTpHaWRnZtzHJZj1P40hyzqRwMAHH+fXNCl"
                "i7M2B6kHpRkYIK5OOuen1o4ySBwDjGM//qoB3cYJx1OSSfX8OKesJ8t3DopXadpOCc+lMVfM+XAJ"
                "9cYzQNx5UYIXGffr+dBB2gEnPYdTSDJTaoJbpjGc/h+Jpd/8R+8T1A4/z/hQS2SVHzD25/z1pNx4"
                "wMnv3z+v6UuMsewAHB6j0FISQ/GcdT3owWAz7bSMD8KTGD8pbuOP8+lSxKhm/eOUU9WxnB7VHkZJ"
                "LHkdQcf/AK6M5I2l2YncQe9C/wCrb0zx9Oe/b/69CqWwoK/MOD60/cuzqcgDG0dMd/50ikjBOCPQ"
                "gj/PQUmJCAFBIPANWrexkuom8hZJJhklAvRf72agkBV2DAg46H/P+c00rvZM/U9z/n2pWGTuB69P"
                "UY//AF0zdlewz2HpzTkJyCejYBAxyKA+TgcDHOCOn+SaQAgrnkfe7elOBzjJHJ69c8f4UKcOoOWA"
                "I3AN1HpmlYEOWVQAWyqnnHp/hU+pX51G/luzb21vvOfJtoxHGoHGFH+e9VpGEhG5cEAAADAqzY3s"
                "unXSXcXkyMobas8SyLyMcqQR3P8AOqgIw2c7cdOo60uQqkDGenB6jH60DKsMgH2Ix2pQW3fKOTzx"
                "xnv/ACpDkZAU+gxTlbzJNoYx8jqcgVLdReVcTRrJFOVIHmR8q3uKgy3BLMRjPGfrmgMxOOTjORng"
                "d/8AP0qUxu5ZoRJII1UuduQvQc+gzx+VRsg8ve5UEueOppFYp823nHBB46f/AKqUb0YMMjIPTjsR"
                "9KVyHcA46d+/HB4puQRuJznqRx+H8/zoHOMc8Y6Z5/zzU7QOkAnOzYWKj5xkEdfl9P0p9hHaz6hD"
                "FdTmCBpFWR9udoyMnA611fxD0Pw3oWp2sHhzVGvke3VpTjcFOOuR6jnHauL2rtCkkjtxwc//AKqY"
                "xy+Qx47jincc7mJ/E8etW7X7XNFOlqr4KF5BGP4B1zjmqR4UL1JHSnfMXJGG5x6Z59qU4BG1gR1U"
                "gYz69ala8untY7d55WtUZnSEt8isepAPH6VFtJJwmc9C3OTSMnyZIzgYyBSKFLkb8Dr07UuMk4OR"
                "xgdQP/rU9lKyFHQ8HoePfH+f/rUhzuLKB04B47DFNDMQAMcjp6/hQrsQR/s8Z4BxTuSeMZIzwecd"
                "qDuXJyM44OAO/X/PrQWBTdtBPX/I7UnTH909Sf8AP+c0L33c7uoBx+NAjU4G5c4zk9ucYp3y7doA"
                "2jPJ9+9EMzws5SRlV12vt43D0+nSo22gbe/0xRyv3duD3Y04kSEntnOAtBC8cFic9e31oHAOAPw9"
                "TSEYJCDIPXj36fpTuvCgbu4xwOv/ANekbJ4BGGAx64pXG1eozjAb19c04ZOdqADqcnvj86Y3zDGQ"
                "wJB5GTScB9uSQOuO/H/1qcEIXcr4A4HvxTXYZC/KOaMnBIwFxyOppQWdtxwMkYA75NIpJYZJPXr0"
                "GfakyVPPBPDDH6nNGERiw5AOemMU9RhWQnfg9B1P+ef8mlt7Wa7uYra3jZ55GCIg6knoOtEsbwyy"
                "xOCrq5VlxyOcGmjO3kgEcDHPT2/GgnacE5YcZPOKdlmA+bMYGOByOc/h1qLOVIA6EZBpw3OofZ8q"
                "nrk4oIZSSMZPT3pGZ2GHJOOOTnHtinuFVjtbcAQx25AH59xTAwOM7iOBknj0/rQCATyVGPr7H+tB"
                "IPHQZJweh/zmgseOR16g9OlCYA6nrjgD86UxjhejHqfWgAt8qkn37/l9M0uXCLGSME5Bx159aUCM"
                "RZEp37iANvb1yf5UOj+WkhICMcDnoe/H+ev1qSW38iCCbz43Mql9ivlowGwARjg8Z+lQnGF574x3"
                "Pv69c0iuw6Z3DjHPFLgjGegIyf8AP4flSZIUAnqDx3FH8GSp2nPJ4FDI2FQ5Jz1HOBRxt4LA5BGO"
                "hpzybnBG7APbjIpC2SCR7j1/z70gPJY8gsOc/wCFOKjdySV744/n1470OOzd+frSuBl1ycjsR16e"
                "/wCtRjIXrlecjHUVamf7VOJEt44AQBsTJB4AzySSeCarsGQhWGHDYI9D9PxoB2kAY3dfp/XNIWYs"
                "cAgj0Hf6UhLFRkcAcg96FGGPyn7ucHt3pFPzk5IHXj0pSxPOTwSOucE+lI2M44I4AHTFDFt+8Y55"
                "69acxy+4DPbGOox1/KggEH72DxuPPSgnaoOOfXgj3NL8y9cHHPQ/n+n6VJFGRKm0EMWwpznPH6U3"
                "5hnIJGT2+6PXFXLHVLmynkeCeS38xWRzFwdp68Z/SqZJkbLHqM56Ej3p0ZAuFkmi8yPILR7sZH1H"
                "Qe9RjDMDwB2Azg8UmMMc5Azz6UrckkH5e3PUgdaQcsGUkN1IIzilH3vvEcDGMjr/AE/+tS455G0Y"
                "4GecdxV/SNMOq6nbWInhgEzhDNK+AmSOTntz+tdJ8RPBSeC9Zjs476G8SWISHB2sp/2h2z2ri+F5"
                "wAMcevT/AD+dWv7OvTpraiLKc2Ql8o3G07A+M4z6/wCFVf4wSNqnkEDA6U1CAMkjPYYz2p4AU7WJ"
                "U4HQDGe1Ndn439M8Drz/AFpQMNj73bnkfy+tG7GQcA8dM4pQ5xuHJ6c0mC3ysRjOR+vNOO4EKcZX"
                "rkgYx3prHbnOCCeSDT0mdFeNXKI6bX2kgH6+vOPyqMIPM5yVPrxilUFvn6EcZx0+tGSCOPl6nOOc"
                "/wD6qCfusrbsnk4oywUggH05HHvRjLDPzY4yTj6UAHgYwcZOT29falLcZwvX1/zmlZ95BJOfrk4w"
                "P8/nTVUZUbN3TI980ZzjJYd87uvpSjIJGSD/AA84P+cVu+HvFOoeGPt4sBCRe27W0vmIGOG649xW"
                "G2cBtuCo6jue5oXcAB2OcA9v6ilxmMkEAZHQ4JPP+f8A9dMBOSMHLDgE5z3pxVoTtOQQ2COg6d/z"
                "ppbIxlfTjr/ngVPbSwRyET24mXBAG7aBwQD+B596gwAch+c8ZGBijqR3wOBnJPFKAxyD94DBz17c"
                "Gm7m2AdR6ccZqXCSHaxCqFOMc7sc/hSqkZjdmZlI4ChevI7j25psbFFdcBlPLKRjAB/PvTd6hSOS"
                "MDrj+dOALAqXyvGcDHGPWmKrMW2nJAOefz+tK6liSMYxjC9Dim8bOhJznqeOtKMnK5Gc5OMnkZ/+"
                "vSkEANkH1J6cVPLbiOKB/tUUglUsVQ5KEHADccev0qupBHMhBJA96VWLH5mJP+z+lJtGAePY4JoJ"
                "JYk8MPmJK0dSOmfTjOfWnu5VQQeTzg/qKQlt5YDknoD+tLgMTjGe5NN2jAB24PUc5zTgjMemD344"
                "/TtSIrlN44IwAPXrzUjtF5UZSZnkK/ONuMfQ/hUTcDKkkqMZB7/1oYEjBHQ9D1xTdoMfAGSOD0NO"
                "YsGyTuA6nP3h2570btxRcYYE/dPNMJG35sA+mOv+cfrTkDB+2euAcUpByquAOdxGOuaeJGMSqB90"
                "5yeOelMxnO4gDsOvFIcsq8nG76e/+NEhJGQCM9cjv/SkJIPIyvc9vf8AnQRg8Y65OOeMU+PZtcOW"
                "Bx8hHc8fkOlRncVPTGASM1ZtltmvYheF1tjIBLJEMuFz1Az169as6ymlR6zdDRZLiTTQ2IZLkAOR"
                "juPz/Ss9htLYzjp0z+J/M00Bcg7d3YDODmgKXPJz3wB69/8APpRyQQPYdPw/DrTijoilgBvB2k9x"
                "k8/nTo237VAkeT7qAHjvx+tIVKyMpXa6jByOVNS29xLa3kVzEyiSJlcEgMNw9QeDz+FQySNLMZHP"
                "zuSxKgDqfQU0AYxkknqcc4oBBIySDjt/n0pcEjILE9sHPP8ASm44ycE55/Sn4ZsAduRn3pACAPlx"
                "gkjJxSr/ALo5zj0FNHHUA5Prn86kGCrZ69jzke3/ANeg+hVQTyeeB/8AW7VH91tozg9Oev19qXCn"
                "apB3dzjFIGHU+mSMZoPHzLnnp/8AX/Wj5vlG05A4IP5U0qc5PU9DTiMPgDOR0xj/ADzVmyW2e9g+"
                "3PItsXXzjGAXCZGSAeCcdOlNmjRNrowKPllJILYyQNwGcH/PvUBGCQW5/wA+tOU/vMHd8x/h/Q+9"
                "NBJx8v4+3f8AxqRMxg7gpyCuG6j3GeKZ1Q44J9eaaWBxkkjryf50mQQcjn6U5cY5I64HBxUriNnx"
                "nHXbkdK9E+FWheHdd8QtBrl0oCqTHDnYJDn+9n36e1c94z03SdJ8SXlvo161zZRPiM9fqAe/XrXN"
                "gBN3buTjB/CmqArBmzjPBGR+tSxQefKY08sfKSC8iqOOepPX2zUWNwGRjPAwQBSkbgF6A89OB2FK"
                "rKVwSd3bK8fj/jQWOcc7QTyODj/I/WnyQSQrHLLGyxzAunH3hnH5ZFQ5YjkjA9ATmpET5shstnAO"
                "cfQfpUtz5olP2gknA+924/8ArVACB25Pcc9KnW+vf7PGnrczfZDLvFuHJQvjBYDpnoKgZvl3HJ44"
                "Pb/PFNBO/aRkMQen14p7A7mUg5U5+bjpxj27035iw6swGMYpzQyRhS0TBWHUjAbkZw=="
            ),
            good_sha256="fed729cc65f9cd6d948e9527c6619489f69a3316b07a466697b187230291b3a8",
        ),
    ),
}
