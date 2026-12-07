import os                                   # lets Python read environment variables
from dotenv import load_dotenv              # reads the .env file

load_dotenv()                               # copies each KEY=value line from .env into the environment

GEMINI_API_KEY      = os.getenv("GEMINI_API_KEY")      # key for the AI model
SERPER_API_KEY      = os.getenv("SERPER_API_KEY")      # key for Google search results
FACTCHECK_API_KEY   = os.getenv("FACTCHECK_API_KEY")   # optional key for fact-checks
TAVILY_API_KEY      = os.getenv("TAVILY_API_KEY")      # monthly free credits search API
FIRECRAWL_API_KEY   = os.getenv("FIRECRAWL_API_KEY")   # monthly free credits search API
BRIGHTDATA_API_KEY  = os.getenv("BRIGHTDATA_API_KEY")  # monthly free requests search API
GEMINI_MODEL        = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")  # model name with a default
SECRET_KEY = os.getenv("SECRET_KEY", "truthlens-dev-secret-change-me")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()