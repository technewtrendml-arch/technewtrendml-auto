# ടെക് ന്യൂസ് ഫാക്ടറി (@technewtrendml)

ഒരു റണ്ണിൽ കഴിഞ്ഞ 12 മണിക്കൂറിലെ ലോകവാർത്തകളിൽ നിന്ന് രണ്ട് വീഡിയോ:

| ഫയൽ | എവിടേക്ക് | വലുപ്പം |
|---|---|---|
| `output/reel_ig.mp4` | YouTube Short + Instagram റീൽ, 45–55 സെക്കൻഡ്, ഏറ്റവും വലിയ 1 വാർത്ത (പരമാവധി 2) | 1080x1920 |
| `output/bulletin_yt.mp4`, `output/thumbnail_yt.jpg` | YouTube ബുള്ളറ്റിൻ, 4.5–5.5 മിനിറ്റ്, 4–5 വാർത്ത | 1920x1080 |

സ്ക്രിപ്റ്റ് (`ig_script`, `yt_script`), ക്യാപ്ഷൻ, ചാപ്റ്റർ, ക്രെഡിറ്റ്: `output/latest_script.json`

വാർത്ത `fetch_news.py`-ലെ അംഗീകൃത പ്രസിദ്ധീകരണങ്ങളിൽ നിന്ന് മാത്രം. അഭ്യൂഹങ്ങൾ ഒഴിവാക്കും. മൊബൈൽ ലീക്ക് മാത്രം, "കമ്പനി സ്ഥിരീകരിച്ചിട്ടില്ല" എന്ന് പറഞ്ഞുകൊണ്ട്, ഉൾപ്പെടാം. ഉറവിടം ശബ്ദത്തിലും സ്ക്രീനിലും ഉണ്ടാകും.

## ആദ്യ തവണ
1. `python -m venv .venv`, ശേഷം `.venv\Scripts\python.exe -m pip install -r requirements.txt`
2. `.env.example` കോപ്പി ചെയ്ത് `.env` എന്നാക്കി `GEMINI_API_KEY`, `PIXABAY_API_KEY` ചേർക്കുക. രണ്ടും സൗജന്യം.
3. Suno തീം മ്യൂസിക് `assets/news_theme.mp3` (അല്ലെങ്കിൽ `.wav`, `.m4a`) ആയി വെക്കുക. ഇല്ലെങ്കിൽ മ്യൂസിക് ഇല്ലാതെ വീഡിയോ ഉണ്ടാകും.

വേണമെങ്കിൽ ചേർക്കാവുന്ന സൗജന്യ കീകൾ:
- `PEXELS_API_KEY`: കൂടുതൽ സ്റ്റോക്ക് വീഡിയോ.
- `YOUTUBE_API_KEY`: Creative Commons ലൈസൻസുള്ള യഥാർത്ഥ കാർ/പ്രോഡക്റ്റ് വീഡിയോ. ക്രെഡിറ്റ് തനിയെ ചേർക്കും.

## കമാൻഡുകൾ
| ആവശ്യം | കമാൻഡ് |
|---|---|
| രണ്ടും ഉണ്ടാക്കുക, അപ്‌ലോഡ് വേണ്ട | `.venv\Scripts\python.exe main.py --dry-run` |
| ഒന്നു മാത്രം | `.venv\Scripts\python.exe main.py --dry-run --mode short` (അല്ലെങ്കിൽ `--mode bulletin`) |
| ബ്രേക്കിംഗ് റഡാർ | `.venv\Scripts\python.exe main.py --dry-run --mode breaking_watch` |
| ലൈവ് ടെസ്റ്റ് (സംപ്രേഷണം ഇല്ല) | `.venv\Scripts\python.exe live_watchalong.py --url "ലിങ്ക്" --topic MOBILE --test` |
| ലേഔട്ട് സാമ്പിൾ | `.venv\Scripts\python.exe make_sample.py --cloud-voice` |
| YouTube കണക്ട് ചെയ്യുക (ഒരിക്കൽ) | `.venv\Scripts\python.exe auth_youtube.py` |
| Instagram കണക്ട് ചെയ്യുക (ഒരിക്കൽ) | `.venv\Scripts\python.exe upload_reel.py --setup` |
| കണക്ഷൻ പരിശോധിക്കുക | `upload_youtube.py --check`, `upload_reel.py --check` |
| ഉണ്ടാക്കിയ വീഡിയോ മാത്രം അപ്‌ലോഡ് | `upload_youtube.py`, `upload_reel.py` |
| ഉണ്ടാക്കി, കണക്ട് ചെയ്ത അക്കൗണ്ടുകളിൽ അപ്‌ലോഡ് | `.venv\Scripts\python.exe main.py` |
| ടെസ്റ്റുകൾ | `.venv\Scripts\python.exe -m unittest` |

## YouTube കണക്ട് ചെയ്യാൻ
1. console.cloud.google.com-ൽ ചാനലിന്റെ Google അക്കൗണ്ടിൽ ഒരു പ്രോജക്റ്റ് ഉണ്ടാക്കി **YouTube Data API v3** enable ചെയ്യുക.
2. OAuth consent screen: External. **Publish app (In production)** ആക്കുക; Testing-ൽ വെച്ചാൽ കണക്ഷൻ 7 ദിവസം കൊണ്ട് തീരും.
3. Credentials > OAuth client ID > **Desktop app** > Download JSON. ആ ഫയൽ ഈ ഫോൾഡറിൽ `client_secrets.json` എന്ന പേരിൽ വെക്കുക.
4. `.venv\Scripts\python.exe auth_youtube.py` ഓടിച്ച് ബ്രൗസറിൽ @technewtrendml ചാനൽ തിരഞ്ഞെടുക്കുക. മറ്റൊരു ചാനൽ ആണെങ്കിൽ കോഡ് നിരസിക്കും.
5. `youtube_token.json` സേവ് ആകും. അവസാനം കാണിക്കുന്ന വരി GitHub secret `YOUTUBE_TOKEN_JSON` ആയി ചേർക്കുക. ഇത് പാസ്‌വേഡ് പോലെയാണ്, ആർക്കും കൊടുക്കരുത്.

- Google ഓഡിറ്റ് ചെയ്യാത്ത API പ്രോജക്റ്റിൽ നിന്നുള്ള വീഡിയോകൾ YouTube **private** ആയി പൂട്ടും. പബ്ലിക് ആക്കാൻ YouTube API compliance audit വേണം, അല്ലെങ്കിൽ YouTube Studio-യിൽ നേരിട്ട് അപ്‌ലോഡ് ചെയ്യുക.
- `output/thumbnail_yt.jpg` തനിയെ ചേർക്കാൻ youtube.com/verify-ൽ ഫോൺ verify ചെയ്തിരിക്കണം.
- എല്ലാ വീഡിയോയിലും AI disclosure (`containsSyntheticMedia`) ഓണാണ്. monetization തീരുമാനിക്കുന്നത് YouTube ആണ്; ഇത് അതിന് ഉറപ്പല്ല.

## ആവർത്തനം ഒഴിവാക്കൽ
അപ്‌ലോഡ് ചെയ്ത വാർത്തകളുടെ URL-ഉം തലക്കെട്ടും `posted_history.json`-ൽ ചേരും. അടുത്ത റണ്ണിൽ അതേ വാർത്ത, മറ്റൊരു പ്രസിദ്ധീകരണത്തിൽ വന്നാലും, ഒഴിവാക്കാൻ എഡിറ്റർ AI-ക്കും ഈ ലിസ്റ്റ് കൊടുക്കും. ഡ്രൈ-റൺ ഇതിൽ ചേരില്ല.

## Instagram കണക്ട് ചെയ്യാൻ
**എളുപ്പവഴി (Composio, സൗജന്യ പ്ലാൻ):** [platform.composio.dev](https://platform.composio.dev)-ൽ Instagram അക്കൗണ്ട് കണക്ട് ചെയ്ത്, project API key `COMPOSIO_API_KEY` എന്ന പേരിൽ GitHub secret ആയി ചേർക്കുക. @technewtrendml അല്ലാത്ത ഒരു അക്കൗണ്ടിലേക്കും പോസ്റ്റ് ചെയ്യില്ല. Instagram-ന് വീഡിയോ എടുക്കാൻ ഈ repository-യിൽ ഒരു താൽക്കാലിക ബ്രാഞ്ച് ഉണ്ടാക്കി ഉടൻ മായ്ക്കും (repository public ആയിരിക്കണം).

**Facebook പേജ് വഴി:** Facebook പേജുമായി ബന്ധിപ്പിച്ച professional അക്കൗണ്ട് വേണം. `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement` അനുമതിയുള്ള ടോക്കൺ Graph API Explorer-ൽ നിന്ന് എടുത്ത് `upload_reel.py --setup` ഓടിക്കുക. കണക്ട് ചെയ്തിട്ടില്ലെങ്കിൽ റീൽ ഉണ്ടാക്കും, അപ്‌ലോഡ് ചെയ്യില്ല.

App secret, ടോക്കൺ എന്നിവ ആർക്കും കൊടുക്കരുത്.

## ശബ്ദം
എല്ലാ വീഡിയോയിലും **Puck**. ദിവസത്തെ 2 ബുള്ളറ്റിനും Gemini Puck (സൗജന്യ പരിധി ഓരോ മോഡലിനും ദിവസം ഏകദേശം 10 request, ബുള്ളറ്റിന് 4–5). ഷോർട്ടിനും ബ്രേക്കിംഗിനും Google Cloud Puck. ഒന്ന് കിട്ടിയില്ലെങ്കിൽ മറ്റേത് വീഡിയോ മുഴുവൻ വായിക്കും. Google Cloud-ൽ ആദ്യം `ml-IN-Chirp3-HD-Puck`, പിന്നെ `Fenrir`, `Charon`. ലൈവിൽ ആദ്യം തന്നെ Chirp. ഇവയൊന്നും കിട്ടിയില്ലെങ്കിൽ വീഡിയോ ഉണ്ടാക്കാതെ നിർത്തും; മറ്റൊരു ശബ്ദം ഉപയോഗിക്കില്ല.

### Google Cloud ശബ്ദം കണക്ട് ചെയ്യാൻ
- ഈ കമ്പ്യൂട്ടറിൽ: `gcloud auth application-default login` (ഒരിക്കൽ).
- GitHub-ന്: `technewtrendml-voice`-ൽ ഒരു service account ഉണ്ടാക്കി അതിന്റെ JSON മുഴുവനായി secret `GCP_TTS_SA_JSON` ആയി ചേർക്കുക. ഇത് പാസ്‌വേഡ് പോലെയാണ്.
- സ്ക്രിപ്റ്റിലെ ഓരോ ഭാഗത്തിനും രണ്ട് വാചകമുണ്ട്: `tts_text` (ശബ്ദത്തിന് മാത്രം: സിക്കർ നയൻ എക്സ്), `display_text` (സ്ക്രീനിന് മാത്രം: Zeekr 9X). `display_text` ഉണ്ടാക്കുന്നത് `screen_text.py` ആണ്.
- മാസം 10 ലക്ഷം അക്ഷരം വരെ സൗജന്യം. അതിനു മുകളിൽ 10 ലക്ഷത്തിന് $30; 2027 ഫെബ്രുവരി 28 വരെ ക്രെഡിറ്റിൽ നിന്ന്, അതിനുശേഷം കാർഡിൽ നിന്ന്.

## അവതാരകന്റെ ചുണ്ടനക്കം
- `assets/anchor_base.png` (വായ തുറന്നത്), `assets/anchor_closed.png` (വായ അടച്ചത്). മുഖം ഒഴികെ രണ്ടും ഒരുപോലെ ആയിരിക്കണം.
- റീലിന് ആദ്യം HuggingFace-ലെ സൗജന്യ Space നോക്കും. പറ്റിയില്ലെങ്കിൽ ശബ്ദം നോക്കി ഈ കമ്പ്യൂട്ടറിൽത്തന്നെ. 60 സെക്കൻഡിൽ കൂടുതലുള്ള ബുള്ളറ്റിന് എപ്പോഴും കമ്പ്യൂട്ടറിലെ രീതി.
- Space ഉപയോഗിക്കുമ്പോൾ മുഖചിത്രവും ശബ്ദവും ആ പൊതു സെർവറിലേക്ക് പോകും. വേണ്ടെങ്കിൽ `.env`-ൽ `LIP_SYNC=local`.

## ബ്രേക്കിംഗ് റഡാർ (`--mode breaking_watch`)
1. 3 മണിക്കൂറിനുള്ളിലെ തലക്കെട്ടുകളിൽ വലിയ പേരും (iPhone, Tesla, ISRO...) സംഭവവും (launch, hack...) ഒരുമിച്ചുണ്ടോ എന്ന് Python നോക്കും. ഇല്ലെങ്കിൽ Gemini വിളിക്കാതെ നിർത്തും.
2. ഉണ്ടെങ്കിൽ Gemini 10-ൽ മാർക്കിടും. 9-ഓ മുകളിലോ, കൂടാതെ രണ്ടാമതൊരു പ്രസിദ്ധീകരണവും റിപ്പോർട്ട് ചെയ്താൽ മാത്രം വീഡിയോ.
3. വിവരം ആവശ്യത്തിനുണ്ടെങ്കിൽ ചുവന്ന ബാനറുള്ള ബുള്ളറ്റിൻ; കുറവെങ്കിൽ ഷോർട്ട്.

## ലൈവ് (`live_watchalong.py`)
- `.env`-ൽ `YOUTUBE_STREAM_KEY` ചേർത്ത് `--test` ഇല്ലാതെ ഓടിക്കുക. `--rtmp "കീ"` എന്നും കൊടുക്കാം. നിർത്താൻ Ctrl+C.
- ഇവന്റിന്റെ ശബ്ദം കേട്ട് മനസ്സിലാക്കാൻ മാത്രം; അതിന്റെ ശബ്ദമോ ചിത്രമോ പുറത്തേക്ക് പോകില്ല.
- ഉപയോഗിക്കാൻ അനുവാദമുള്ള പ്രസ് ചിത്രങ്ങൾ `assets/live` ഫോൾഡറിൽ ഇടുക; ലൈവിനിടയിലും ചേർക്കാം.
- വിവരണം ഇവന്റിനേക്കാൾ 1–3 മിനിറ്റ് പിന്നിലായിരിക്കും.
- ശബ്ദം Google Cloud Chirp 3 HD Puck. സൗജന്യ Gemini ശബ്ദപരിധി ലൈവ് ഉപയോഗിക്കില്ല. 2 മണിക്കൂർ ലൈവിന് ഏകദേശം 60,000 അക്ഷരം. ഓരോ കമന്റിനും ഒരു സൗജന്യ Gemini text request വേണം.
- YouTube Studio-യിൽ ലൈവിന്റെ "Altered content" എന്നത് Yes ആക്കുക.

## GitHub Actions (`auto_reels.yml`)
| റൺ തുടങ്ങുന്നത് (IST) | YouTube-ൽ public ആകുന്നത് | എന്ത് |
|---|---|---|
| 5:45 AM, 4:45 PM | 7:00 AM, 6:00 PM | ബുള്ളറ്റിൻ |
| 8:00 AM, 10:00 AM, 7:00 PM, 9:00 PM | 9:00 AM, 11:00 AM, 8:00 PM, 10:00 PM | ഷോർട്ട് |
| ഓരോ അര മണിക്കൂറിലും | ഉടൻ | റഡാർ (`LIVE_UPLOAD`, `BREAKING_WATCH` എന്നിവ `false` ആക്കാത്തിടത്തോളം) |

- Secrets: `.env`-ലെ അതേ പേരുകളും `YOUTUBE_TOKEN_JSON`-ഉം. `assets/news_theme.*` റെപ്പോയിൽ ചേർക്കുക.
- ഷെഡ്യൂൾ ചെയ്ത അപ്‌ലോഡുകളും ബ്രേക്കിംഗ് റഡാറും സ്വയമേവ ഓണാണ്. നിർത്താൻ Repository Variable `LIVE_UPLOAD` = `false` (അല്ലെങ്കിൽ റഡാർ മാത്രം നിർത്താൻ `BREAKING_WATCH` = `false`) ചേർക്കുക; വീഡിയോകൾ private ആയി നിർത്താൻ `YOUTUBE_PRIVACY` = `private`.
- വീഡിയോ നേരത്തെ private ആയി അപ്‌ലോഡ് ചെയ്യും, `publishAt` സമയത്ത് YouTube അത് public ആക്കും. റൺ വൈകി ആ സമയം കഴിഞ്ഞാൽ ഉടൻ public ആകും.
- YouTube API audit കഴിയാത്ത Google പ്രോജക്ടിൽ നിന്നുള്ള വീഡിയോകൾ YouTube private ആയി പൂട്ടും: https://support.google.com/youtube/contact/yt_api_form
- Instagram-ന് സമയം നിശ്ചയിക്കാനാവില്ല; വീഡിയോ തീർന്നാലുടൻ പോകും. ദിവസം ഒരു റീൽ മാത്രം (`upload_reel.py`-ലെ `DAILY_REELS`).
- സ്ക്രിപ്റ്റ് എഴുതാൻ ഒരൊറ്റ `GEMINI_API_KEY`. Gemini തിരക്കിലായാൽ അതേ കീയിൽ Gemma 4 (സൗജന്യം). വേണമെങ്കിൽ സൗജന്യ, കാർഡ് ആവശ്യമില്ലാത്ത `OPENROUTER_API_KEY` (ദിവസം 50 request, `:free` മാത്രം) അല്ലെങ്കിൽ `GROQ_API_KEY` (Groq free tier) ചേർക്കാം; ഇവ എഴുതാൻ മാത്രം, വസ്തുതാ പരിശോധനയ്ക്കല്ല.
- Telegram: secrets `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`. കിട്ടുന്ന വിധം `telegram_notify.py`-ൽ. Apple, Samsung, BYD, Xiaomi, Google, SpaceX, ISRO ലൈവ് ഇവന്റുകളും ബ്രേക്കിംഗ് വീഡിയോകളും റഡാർ അറിയിക്കും.
- YouTube-ലേക്ക് ദിവസം പരമാവധി 6 വീഡിയോ. അതുകഴിഞ്ഞാൽ Instagram മാത്രം തുടരും.
- private റെപ്പോയുടെ സൗജന്യ മിനിറ്റിന് മാസപരിധിയുണ്ട്; ദിവസം 6 വീഡിയോയും റഡാറും അതിൽ ഒതുങ്ങില്ല. public റെപ്പോയ്ക്ക് പരിധിയില്ല, പക്ഷേ കോഡും അവതാരകന്റെ ചിത്രവും മ്യൂസിക്കും എല്ലാവർക്കും കാണാം.
