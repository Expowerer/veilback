-- Migration 0040 (RULES W7.4, K10.1; with the dev flag every cycle counts as a test cycle). No BEGIN/COMMIT.
--
-- The view-as view of 0038 filtered public.cycle by the TEST name. «Переглянути як…» exists only where the web process
-- starts with SURVEYS_DEV_TEST_LAUNCH=1 on surveys_dev (or in the local POC): settings.load_settings refuses
-- SURVEYS_VIEW_AS_ADMINS anywhere else, so the search path never reaches this view on prod. There every cycle is test data,
-- so the view no longer filters. Still read-only (SELECT only), still the only thing the viewing connection sees first.
CREATE OR REPLACE VIEW view_as.cycle AS SELECT * FROM public.cycle;
