"""TEST-ONLY demo data for the 'Система' screen: the service-health rows that have no table in the POC (app version,
Teams queue, backups, mail sender). Used only when settings.test_mode is true; a real launch shows 'немає даних'."""

HEALTH = (
    ("Застосунок", "версія 1.4.0, аптайм 21 день"),
    ("Черга Teams-нагадувань", "0 у черзі"),
    ("Резервні копії", "остання сьогодні 03:00"),
    ("Пошта-відправник", "SPF/DKIM у нормі"),
)
