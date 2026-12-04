from __future__ import annotations

from typing import Any

import requests

from viral_pipeline.config import Settings
from viral_pipeline.domain import Trend, YouTubeVideo
from viral_pipeline.providers import (
    CompilationQueryProvider,
    YouTubeApiClient,
    YouTubeApiError,
    YouTubeDataProvider,
    YouTubeTrendProvider,
    _domain_relevance_score,
    _shorts_search_queries,
)
from viral_pipeline.source_history import SourceHistory


class FakeYouTubeClient:
    def __init__(
        self,
        topic_hits: list[dict[str, Any]] | None = None,
        compilation_hits: list[dict[str, Any]] | None = None,
    ) -> None:
        self.topic_hits = topic_hits or []
        self.compilation_hits = compilation_hits or []
        self.search_queries: list[str] = []

    def most_popular_videos(
        self,
        *,
        region_code: str,
        max_results: int,
        category_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": "popular-1",
                "snippet": {
                    "title": "Tiny desk setup transformations are everywhere",
                    "tags": ["tiny desk setup", "desk transformation", "workspace"],
                },
                "statistics": {"viewCount": "2500000"},
            },
            {
                "id": "popular-2",
                "snippet": {
                    "title": "Creator reacts to tiny desk setup trend",
                    "tags": ["tiny desk setup", "setup tour"],
                },
                "statistics": {"viewCount": "900000"},
            },
        ][:max_results]

    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        self.search_queries.append(query)
        if query == "tiny desk setup":
            return self.topic_hits[:max_results]
        if query == "tiny desk setup compilation":
            return self.compilation_hits[:max_results]
        return []


class FakeShortsClient:
    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        assert video_duration == "short"
        assert relevance_language == "en"
        return [
            {"id": {"videoId": "seen-1"}},
            {"id": {"videoId": "fresh-1"}},
            {"id": {"videoId": "hindi-1"}},
        ][:max_results]

    def videos_by_id(self, video_ids: list[str]) -> list[dict[str, Any]]:
        return [
            {
                "id": video_id,
                "snippet": {
                    "title": (
                        "यह मजेदार बच्चा है"
                        if video_id == "hindi-1"
                        else f"{video_id} funny kids shorts"
                    ),
                    "channelTitle": "Fixture Channel",
                    "publishedAt": "2026-08-08T00:00:00Z",
                },
                "contentDetails": {"duration": "PT12S"},
                "statistics": {"viewCount": "1000", "likeCount": "50", "commentCount": "5"},
            }
            for video_id in video_ids
        ]


class FakeKidsQualityClient:
    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {"id": {"videoId": "generic-funny"}},
            {"id": {"videoId": "toddler-prank"}},
            {"id": {"videoId": "cartoon-kids"}},
            {"id": {"videoId": "baby-reaction"}},
        ][:max_results]

    def videos_by_id(self, video_ids: list[str]) -> list[dict[str, Any]]:
        fixtures = {
            "generic-funny": {
                "title": "Best funny viral shorts",
                "description": "Random meme comedy clip",
                "tags": ["funny", "viral"],
                "viewCount": "2000000",
                "likeCount": "200000",
            },
            "toddler-prank": {
                "title": "Funny toddler prank reaction #shorts",
                "description": "Little kid reacts to a harmless family prank",
                "tags": ["toddler", "prank", "reaction", "funny kids"],
                "viewCount": "500000",
                "likeCount": "50000",
            },
            "cartoon-kids": {
                "title": "Funny kids cartoon song #shorts",
                "description": "Animated nursery rhyme",
                "tags": ["kids", "cartoon", "song"],
                "viewCount": "900000",
                "likeCount": "30000",
            },
            "baby-reaction": {
                "title": "Hilarious baby reaction to lemon #shorts",
                "description": "Cute baby laughing with family",
                "tags": ["baby", "reaction", "laughing", "cute"],
                "viewCount": "700000",
                "likeCount": "70000",
            },
        }
        return [
            {
                "id": video_id,
                "snippet": {
                    "title": fixtures[video_id]["title"],
                    "description": fixtures[video_id]["description"],
                    "tags": fixtures[video_id]["tags"],
                    "channelTitle": "Fixture Channel",
                    "publishedAt": "2026-08-08T00:00:00Z",
                },
                "contentDetails": {"duration": "PT12S"},
                "statistics": {
                    "viewCount": fixtures[video_id]["viewCount"],
                    "likeCount": fixtures[video_id]["likeCount"],
                    "commentCount": "5",
                },
            }
            for video_id in video_ids
        ]


class FakeFootballQualityClient:
    def __init__(self) -> None:
        self.search_queries: list[str] = []
        self.max_results: list[int] = []
        self.published_after_values: list[object | None] = []

    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        self.search_queries.append(query)
        self.max_results.append(max_results)
        self.published_after_values.append(published_after)
        return [
            {"id": {"videoId": "gameplay"}},
            {"id": {"videoId": "goal"}},
            {"id": {"videoId": "transfer-news"}},
            {"id": {"videoId": "arabic-title"}},
            {"id": {"videoId": "football-talk"}},
            {"id": {"videoId": "asmr-title"}},
            {"id": {"videoId": "save"}},
        ][:max_results]

    def videos_by_id(self, video_ids: list[str]) -> list[dict[str, Any]]:
        fixtures = {
            "gameplay": {
                "title": "EAFC gameplay impossible goal #shorts",
                "description": "Football game highlights",
                "tags": ["eafc", "gameplay", "fifa"],
                "viewCount": "3000000",
                "likeCount": "250000",
            },
            "goal": {
                "title": "Unbelievable last minute football goal #shorts",
                "description": "The stadium crowd explodes after an impossible volley.",
                "tags": ["football", "goal", "last minute", "volley", "soccer"],
                "viewCount": "900000",
                "likeCount": "90000",
            },
            "transfer-news": {
                "title": "Football transfer news today #shorts",
                "description": "Latest transfer rumors and podcast reaction",
                "tags": ["football", "transfer", "news", "podcast"],
                "viewCount": "2000000",
                "likeCount": "100000",
            },
            "arabic-title": {
                "title": "جنون خطة ارسنال 🥶🔥",
                "description": "Football moments and Arsenal goals",
                "tags": ["football", "goal", "soccer"],
                "viewCount": "1200000",
                "likeCount": "80000",
            },
            "football-talk": {
                "title": "IShowSpeed football talk gets wild #shorts",
                "description": "Reaction stream talking about football",
                "tags": ["football", "talk", "reaction", "ishowspeed"],
                "viewCount": "1500000",
                "likeCount": "100000",
            },
            "asmr-title": {
                "title": "#asmr",
                "description": "Football goal sounds and viral football moments",
                "tags": ["asmr", "football", "goal", "soccer"],
                "viewCount": "2000000",
                "likeCount": "100000",
            },
            "save": {
                "title": "Crazy goalkeeper penalty save #shorts",
                "description": "Goalkeeper save in a cup match with fans going wild.",
                "tags": ["football", "goalkeeper", "penalty", "save", "soccer"],
                "viewCount": "600000",
                "likeCount": "70000",
            },
        }
        return [
            {
                "id": video_id,
                "snippet": {
                    "title": fixtures[video_id]["title"],
                    "description": fixtures[video_id]["description"],
                    "tags": fixtures[video_id]["tags"],
                    "channelTitle": "Fixture Channel",
                    "publishedAt": "2026-08-08T00:00:00Z",
                },
                "contentDetails": {"duration": "PT14S"},
                "statistics": {
                    "viewCount": fixtures[video_id]["viewCount"],
                    "likeCount": fixtures[video_id]["likeCount"],
                    "commentCount": "5",
                },
            }
            for video_id in video_ids
        ]


class FakeCricketQualityClient:
    def __init__(self) -> None:
        self.search_queries: list[str] = []
        self.published_after_values: list[object | None] = []

    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        self.search_queries.append(query)
        self.published_after_values.append(published_after)
        return [
            {"id": {"videoId": "gameplay"}},
            {"id": {"videoId": "catch"}},
            {"id": {"videoId": "fantasy-news"}},
            {"id": {"videoId": "six"}},
        ][:max_results]

    def videos_by_id(self, video_ids: list[str]) -> list[dict[str, Any]]:
        fixtures = {
            "gameplay": {
                "title": "Cricket 24 gameplay impossible catch #shorts",
                "description": "Cricket game highlights",
                "tags": ["cricket", "gameplay", "gaming"],
                "viewCount": "3000000",
                "likeCount": "250000",
            },
            "catch": {
                "title": "Unreal cricket catch at the boundary #shorts",
                "description": "The fielder takes an impossible catch in a packed stadium.",
                "tags": ["cricket", "catch", "fielding", "unreal"],
                "viewCount": "900000",
                "likeCount": "90000",
            },
            "fantasy-news": {
                "title": "Cricket fantasy team prediction today #shorts",
                "description": "Dream11 prediction and score update",
                "tags": ["cricket", "fantasy", "prediction", "news"],
                "viewCount": "2000000",
                "likeCount": "100000",
            },
            "six": {
                "title": "Insane cricket six in the last over #shorts",
                "description": "A batter hits a huge six to finish the match.",
                "tags": ["cricket", "six", "batting", "last over", "finish"],
                "viewCount": "800000",
                "likeCount": "70000",
            },
        }
        return [
            {
                "id": video_id,
                "snippet": {
                    "title": fixtures[video_id]["title"],
                    "description": fixtures[video_id]["description"],
                    "tags": fixtures[video_id]["tags"],
                    "channelTitle": "Fixture Channel",
                    "publishedAt": "2026-08-08T00:00:00Z",
                },
                "contentDetails": {"duration": "PT14S"},
                "statistics": {
                    "viewCount": fixtures[video_id]["viewCount"],
                    "likeCount": fixtures[video_id]["likeCount"],
                    "commentCount": "5",
                },
            }
            for video_id in video_ids
        ]


class FakeQuotaLimitedClient:
    def search_videos(
        self,
        *,
        query: str,
        max_results: int,
        order: str = "relevance",
        published_after: object | None = None,
        region_code: str | None = None,
        video_duration: str | None = None,
        relevance_language: str | None = None,
    ) -> list[dict[str, Any]]:
        raise YouTubeApiError("quota exceeded", status_code=429)

    def videos_by_id(self, video_ids: list[str]) -> list[dict[str, Any]]:
        return []


def test_youtube_trend_provider_selects_compilation_backed_topic() -> None:
    client = FakeYouTubeClient(
        topic_hits=[
            {
                "id": {"videoId": "topic-1"},
                "snippet": {"title": "Trying tiny desk setup challenge"},
            },
            {"id": {"videoId": "topic-2"}, "snippet": {"title": "Tiny desk setup trend attempt"}},
            {"id": {"videoId": "topic-3"}, "snippet": {"title": "Friends doing tiny desk setup"}},
        ],
        compilation_hits=[
            {
                "id": {"videoId": "compilation-1"},
                "snippet": {"title": "Tiny desk setup challenge compilation"},
            },
            {
                "id": {"videoId": "compilation-2"},
                "snippet": {"title": "Best tiny desk setup trend moments"},
            },
        ],
    )
    provider = YouTubeTrendProvider(
        Settings(_env_file=None, max_trends=3),
        client,  # type: ignore[arg-type]
    )

    trends = provider.discover(limit=1)

    assert len(trends) == 1
    assert trends[0].title == "tiny desk setup"
    assert trends[0].source == "youtube_most_popular_with_topic_and_compilation_probes"
    assert trends[0].metadata["topic_probe_count"] == 3
    assert trends[0].metadata["compilation_probe_count"] == 2
    assert "tiny desk setup" in client.search_queries
    assert any(query.endswith(" compilation") for query in client.search_queries)


def test_youtube_trend_provider_requires_recent_compilation_hits() -> None:
    provider = YouTubeTrendProvider(
        Settings(_env_file=None, max_trends=3),
        FakeYouTubeClient(
            topic_hits=[
                {"id": {"videoId": "topic-1"}, "snippet": {"title": "Trying tiny desk setup"}},
                {"id": {"videoId": "topic-2"}, "snippet": {"title": "Tiny desk setup trend"}},
                {"id": {"videoId": "topic-3"}, "snippet": {"title": "Doing tiny desk setup"}},
            ],
            compilation_hits=[],
        ),  # type: ignore[arg-type]
    )

    assert provider.discover(limit=1) == []


def test_youtube_trend_provider_requires_recent_topic_hits() -> None:
    provider = YouTubeTrendProvider(
        Settings(_env_file=None, max_trends=3),
        FakeYouTubeClient(
            topic_hits=[],
            compilation_hits=[
                {
                    "id": {"videoId": "compilation-1"},
                    "snippet": {"title": "Tiny desk setup challenge compilation"},
                },
                {
                    "id": {"videoId": "compilation-2"},
                    "snippet": {"title": "Tiny desk setup trend compilation"},
                },
            ],
        ),  # type: ignore[arg-type]
    )

    assert provider.discover(limit=1) == []


def test_youtube_trend_provider_rejects_entities_without_activity_evidence() -> None:
    client = FakeYouTubeClient(
        topic_hits=[
            {"id": {"videoId": "topic-1"}, "snippet": {"title": "Tiny desk setup official"}},
            {"id": {"videoId": "topic-2"}, "snippet": {"title": "Tiny desk setup interview"}},
            {"id": {"videoId": "topic-3"}, "snippet": {"title": "Tiny desk setup performance"}},
        ],
        compilation_hits=[
            {"id": {"videoId": "compilation-1"}, "snippet": {"title": "Tiny desk setup clips"}},
            {"id": {"videoId": "compilation-2"}, "snippet": {"title": "Tiny desk setup videos"}},
        ],
    )
    provider = YouTubeTrendProvider(
        Settings(_env_file=None, max_trends=3),
        client,  # type: ignore[arg-type]
    )

    assert provider.discover(limit=1) == []


def test_compilation_query_provider_prefers_unused_query_bucket(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="kids_funny",
        source_history_path=tmp_path / "source_video_history.json",
        source_languages="en",
        compilation_queries="funny kids shorts,toddler reaction shorts,kids bloopers shorts",
    )
    SourceHistory(settings.source_history_path).mark_query_used(
        "funny kids shorts",
        "previous-run",
        language="en",
    )

    trends = CompilationQueryProvider(settings).discover(limit=2)

    assert trends[0].title in {"toddler reaction shorts", "kids bloopers shorts"}
    assert "funny kids shorts" not in {trend.title for trend in trends}


def test_compilation_query_provider_rotates_query_language_bucket(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="kids_funny",
        source_history_path=tmp_path / "source_video_history.json",
        source_languages="en,hi",
        compilation_queries="funny kids shorts",
    )
    SourceHistory(settings.source_history_path).mark_query_used(
        "funny kids shorts",
        "previous-run",
        language="en",
    )

    trends = CompilationQueryProvider(settings).discover(limit=1)

    assert trends[0].title == "funny kids shorts"
    assert trends[0].metadata["source_language"] == "hi"


def test_settings_apply_domain_specific_defaults() -> None:
    kids = Settings(_env_file=None, content_domain="kids_funny")
    football = Settings(_env_file=None, content_domain="football")
    cricket = Settings(_env_file=None, content_domain="cricket")
    basketball = Settings(_env_file=None, content_domain="basketball")
    tennis = Settings(_env_file=None, content_domain="tennis")
    formula1 = Settings(_env_file=None, content_domain="formula1")
    volleyball = Settings(_env_file=None, content_domain="volleyball")
    inappropriate = Settings(_env_file=None, content_domain="inappropriate")
    wwe = Settings(_env_file=None, content_domain="wwe")
    chess = Settings(_env_file=None, content_domain="chess")

    assert kids.content_label == "Funny Kid Clips"
    assert kids.source_languages == "en,hi"
    assert kids.compilation_queries.split(",")[0] == "funny toddler fails shorts"

    assert football.content_label == "Football Moments"
    assert football.source_languages == "en"
    assert football.football_query_adjectives.split(",")[0] == "unreal"
    assert football.football_query_types.split(",")[0] == "football saves"

    assert cricket.content_label == "Cricket Moments"
    assert cricket.source_languages == "en"
    assert cricket.cricket_query_adjectives.split(",")[0] == "unreal"
    assert cricket.cricket_query_types.split(",")[0] == "cricket catches"

    assert basketball.content_label == "Basketball Moments"
    assert basketball.source_languages == "en"
    assert basketball.basketball_query_adjectives.split(",")[0] == "unreal"
    assert basketball.basketball_query_types.split(",")[0] == "basketball dunks"

    assert tennis.content_label == "Tennis Moments"
    assert tennis.source_languages == "en"
    assert tennis.tennis_query_adjectives.split(",")[0] == "unreal"
    assert tennis.tennis_query_types.split(",")[0] == "tennis rallies"

    assert formula1.content_label == "Formula 1 Moments"
    assert formula1.source_languages == "en"
    assert formula1.formula1_query_adjectives.split(",")[0] == "unreal"
    assert formula1.formula1_query_types.split(",")[0] == "formula 1 overtakes"

    assert volleyball.content_label == "Volleyball Moments"
    assert volleyball.source_languages == "en"
    assert volleyball.volleyball_query_adjectives.split(",")[0] == "unreal"
    assert volleyball.volleyball_query_types.split(",")[0] == "volleyball spikes"

    assert inappropriate.content_label == "Inappropriate Moments"
    assert inappropriate.source_languages == "en"
    assert inappropriate.inappropriate_query_pillars.split(",")[0] == "out of pocket funny comments"

    assert wwe.content_label == "WWE Moments"
    assert wwe.source_languages == "en"
    assert wwe.wwe_query_adjectives.split(",")[0] == "unreal"
    assert wwe.wwe_query_types.split(",")[0] == "wwe finishers"

    assert chess.content_label == "Chess Moments"
    assert chess.source_languages == "en"
    assert chess.chess_query_adjectives.split(",")[0] == "unreal"
    assert chess.chess_query_types.split(",")[0] == "chess moves"


def test_football_compilation_query_provider_enforces_football_keyword(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="football",
        source_history_path=tmp_path / "football_source_video_history.json",
        source_languages="en",
        compilation_queries="crazy goals shorts,penalty saves shorts",
        football_query_adjectives="",
        football_query_types="",
    )

    trends = CompilationQueryProvider(settings).discover(limit=2)

    assert {trend.title for trend in trends} == {
        "football crazy goals shorts",
        "football penalty saves shorts",
    }
    assert {trend.metadata["raw_query"] for trend in trends} == {
        "football crazy goals shorts",
        "football penalty saves shorts",
    }


def test_football_compilation_query_provider_generates_adjective_type_combinations(
    tmp_path,
) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="football",
        source_history_path=tmp_path / "football_source_video_history.json",
        source_languages="en",
        compilation_queries=(
            "unreal football saves shorts,epic football saves shorts,"
            "unreal football penalties shorts,epic football penalties shorts"
        ),
        football_query_adjectives="unreal,epic",
        football_query_types="football saves,football penalties",
    )
    SourceHistory(settings.source_history_path).mark_query_used(
        "unreal football saves shorts",
        "previous-run",
        language="en",
    )

    trends = CompilationQueryProvider(settings).discover(limit=3)

    titles = {trend.title for trend in trends}
    assert "unreal football saves shorts" not in titles
    assert titles <= {
        "epic football saves shorts",
        "unreal football penalties shorts",
        "epic football penalties shorts",
    }
    assert len(titles) == 3
    assert all(trend.title.endswith(" shorts") for trend in trends)


def test_football_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="football")

    queries = _shorts_search_queries("unreal football saves shorts", "en", settings)

    assert queries
    assert all("football" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("save", "saves", "goalkeeper", "keeper"))
        for query in queries
    )
    assert not any("viral football moments" in query.lower() for query in queries)
    assert not any(
        "football goals shorts" == query.lower().replace(" english", "")
        for query in queries
    )


def test_cricket_compilation_query_provider_generates_adjective_type_combinations(
    tmp_path,
) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="cricket",
        source_history_path=tmp_path / "cricket_source_video_history.json",
        source_languages="en",
        compilation_queries=(
            "unreal cricket catches shorts,epic cricket catches shorts,"
            "unreal cricket wickets shorts,epic cricket wickets shorts"
        ),
        cricket_query_adjectives="unreal,epic",
        cricket_query_types="cricket catches,cricket wickets",
    )
    SourceHistory(settings.source_history_path).mark_query_used(
        "unreal cricket catches shorts",
        "previous-run",
        language="en",
    )

    trends = CompilationQueryProvider(settings).discover(limit=3)

    titles = {trend.title for trend in trends}
    assert "unreal cricket catches shorts" not in titles
    assert titles <= {
        "epic cricket catches shorts",
        "unreal cricket wickets shorts",
        "epic cricket wickets shorts",
    }
    assert len(titles) == 3
    assert all(trend.title.endswith(" shorts") for trend in trends)


def test_cricket_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="cricket")

    queries = _shorts_search_queries("unreal cricket catches shorts", "en", settings)

    assert queries
    assert all("cricket" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("catch", "catches", "fielding"))
        for query in queries
    )
    assert not any("viral cricket moments" in query.lower() for query in queries)


def test_basketball_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="basketball")

    queries = _shorts_search_queries("unreal basketball dunks shorts", "en", settings)

    assert queries
    assert all("basketball" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("dunk", "slam", "poster"))
        for query in queries
    )
    assert not any("viral basketball moments" in query.lower() for query in queries)


def test_basketball_relevance_rejects_gameplay() -> None:
    settings = Settings(_env_file=None, content_domain="basketball")
    real_moment = YouTubeVideo(
        id="dunk",
        trend_id="trend-1",
        title="Insane basketball poster dunk #shorts",
        url="https://www.youtube.com/watch?v=dunk",
        channel_title="Basketball Moments",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["basketball", "dunk", "insane", "nba"]},
    )
    gameplay = real_moment.model_copy(
        update={
            "id": "gameplay",
            "title": "NBA 2K basketball gameplay #shorts",
            "metadata": {"tags": ["basketball", "nba 2k", "gameplay"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, gameplay, gameplay.title) < 0.55


def test_tennis_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="tennis")

    queries = _shorts_search_queries("unreal tennis rallies shorts", "en", settings)

    assert queries
    assert all("tennis" in query.lower() for query in queries)
    assert all(any(term in query.lower() for term in ("rally", "rallies")) for query in queries)
    assert not any("viral tennis moments" in query.lower() for query in queries)


def test_tennis_relevance_rejects_tutorials_and_games() -> None:
    settings = Settings(_env_file=None, content_domain="tennis")
    real_moment = YouTubeVideo(
        id="rally",
        trend_id="trend-1",
        title="Unreal tennis rally winner #shorts",
        url="https://www.youtube.com/watch?v=rally",
        channel_title="Tennis Moments",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["tennis", "rally", "winner", "atp"]},
    )
    game = real_moment.model_copy(
        update={
            "id": "game",
            "title": "Tennis Clash gameplay tutorial #shorts",
            "metadata": {"tags": ["tennis", "clash", "gameplay", "tutorial"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, game, game.title) < 0.55


def test_formula1_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="formula1")

    queries = _shorts_search_queries("unreal f1 overtakes shorts", "en", settings)

    assert queries
    assert all("formula 1" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("overtake", "overtaking", "pass"))
        for query in queries
    )
    assert not any("viral formula 1 moments" in query.lower() for query in queries)


def test_formula1_relevance_rejects_simulator_gameplay() -> None:
    settings = Settings(_env_file=None, content_domain="formula1")
    real_moment = YouTubeVideo(
        id="overtake",
        trend_id="trend-1",
        title="Insane Formula 1 overtake on the last lap #shorts",
        url="https://www.youtube.com/watch?v=overtake",
        channel_title="Formula 1 Moments",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["formula 1", "f1", "overtake", "last lap"]},
    )
    gameplay = real_moment.model_copy(
        update={
            "id": "gameplay",
            "title": "Formula 1 simulator gameplay tutorial #shorts",
            "metadata": {"tags": ["formula 1", "simulator", "gameplay", "tutorial"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, gameplay, gameplay.title) < 0.55


def test_volleyball_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="volleyball")

    queries = _shorts_search_queries("unreal volleyball spikes shorts", "en", settings)

    assert queries
    assert all("volleyball" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("spike", "spikes", "kill", "attack"))
        for query in queries
    )
    assert not any(
        "volleyball blocks shorts" == query.lower().replace(" english", "")
        for query in queries
    )


def test_volleyball_relevance_rejects_gameplay() -> None:
    settings = Settings(_env_file=None, content_domain="volleyball")
    real_moment = YouTubeVideo(
        id="spike",
        trend_id="trend-1",
        title="Insane volleyball spike and block #shorts",
        url="https://www.youtube.com/watch?v=spike",
        channel_title="Volleyball Moments",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["volleyball", "spike", "block", "insane"]},
    )
    gameplay = real_moment.model_copy(
        update={
            "id": "gameplay",
            "title": "Volleyball Champions gameplay tutorial #shorts",
            "metadata": {"tags": ["volleyball", "gameplay", "tutorial"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, gameplay, gameplay.title) < 0.55


def test_inappropriate_short_queries_stay_inside_selected_pillar() -> None:
    settings = Settings(_env_file=None, content_domain="inappropriate")

    queries = _shorts_search_queries("savage comebacks shorts", "en", settings)

    assert queries
    assert all(
        any(term in query.lower() for term in ("savage", "comeback", "reply", "replies"))
        for query in queries
    )
    assert not any("double entendre" in query.lower() for query in queries)


def test_inappropriate_relevance_rejects_explicit_content() -> None:
    settings = Settings(_env_file=None, content_domain="inappropriate")
    real_moment = YouTubeVideo(
        id="comeback",
        trend_id="trend-1",
        title="Savage comeback during an awkward funny conversation #shorts",
        url="https://www.youtube.com/watch?v=comeback",
        channel_title="FlawedInappropriate",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["savage", "comeback", "awkward", "funny"]},
    )
    explicit = real_moment.model_copy(
        update={
            "id": "explicit",
            "title": "Explicit adult comedy clip #shorts",
            "metadata": {"tags": ["explicit", "adult", "sexual"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, explicit, explicit.title) < 0.55


def test_wwe_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="wwe")

    queries = _shorts_search_queries("unreal wwe finishers shorts", "en", settings)

    assert queries
    assert all(
        any(term in query.lower() for term in ("finisher", "finishers", "finishing"))
        for query in queries
    )
    assert all("wwe" in query.lower() for query in queries)
    assert not any(
        "wwe returns shorts" == query.lower().replace(" english", "") for query in queries
    )


def test_wwe_relevance_rejects_gameplay() -> None:
    settings = Settings(_env_file=None, content_domain="wwe")
    real_moment = YouTubeVideo(
        id="finisher",
        trend_id="trend-1",
        title="Insane WWE finisher in the ring #shorts",
        url="https://www.youtube.com/watch?v=finisher",
        channel_title="FlawedWWE",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["wwe", "finisher", "wrestling", "insane"]},
    )
    gameplay = real_moment.model_copy(
        update={
            "id": "gameplay",
            "title": "WWE 2K gameplay tutorial #shorts",
            "metadata": {"tags": ["wwe", "2k", "gameplay", "tutorial"]},
        }
    )

    assert _domain_relevance_score(settings, real_moment, real_moment.title) >= 0.55
    assert _domain_relevance_score(settings, gameplay, gameplay.title) < 0.55


def test_chess_short_queries_stay_inside_selected_theme() -> None:
    settings = Settings(_env_file=None, content_domain="chess")

    queries = _shorts_search_queries("unreal chess checkmates shorts", "en", settings)

    assert queries
    assert all("chess" in query.lower() for query in queries)
    assert all(
        any(term in query.lower() for term in ("checkmate", "mate")) for query in queries
    )
    assert not any(
        "chess sacrifices shorts" == query.lower().replace(" english", "")
        for query in queries
    )


def test_chess_relevance_rejects_unrelated_content() -> None:
    settings = Settings(_env_file=None, content_domain="chess")
    chess_moment = YouTubeVideo(
        id="checkmate",
        trend_id="trend-1",
        title="Brilliant chess checkmate in a wild time scramble #shorts",
        url="https://www.youtube.com/watch?v=checkmate",
        channel_title="Chess Moments",
        view_count=1_000_000,
        like_count=100_000,
        metadata={"tags": ["chess", "checkmate", "time scramble", "brilliant"]},
    )
    unrelated = chess_moment.model_copy(
        update={
            "id": "unrelated",
            "title": "Minecraft chessboard animation trailer #shorts",
            "metadata": {"tags": ["minecraft", "animation", "trailer"]},
        }
    )

    assert _domain_relevance_score(settings, chess_moment, chess_moment.title) >= 0.55
    assert _domain_relevance_score(settings, unrelated, unrelated.title) < 0.55


def test_youtube_short_search_filters_seen_video_ids(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="kids_funny",
        source_history_path=tmp_path / "source_video_history.json",
        youtube_api_key="test-key",
        max_source_video_seconds=30,
        source_languages="en",
    )
    SourceHistory(settings.source_history_path).mark_videos_seen(
        [
            YouTubeVideo(
                id="seen-1",
                trend_id="trend-1",
                title="previously used short",
                url="https://www.youtube.com/watch?v=seen-1",
            )
        ],
        run_id="previous-run",
        query="funny kids shorts",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    provider.client = FakeShortsClient()  # type: ignore[assignment]
    unused_downloads = provider.search_compilations(
        trend=Trend(
            id="trend-1", title="funny kids shorts", source="test",
            metadata={"source_language": "en"},
        ),
        limit=2,
    )
    assert "seen-1" in {video.id for video in unused_downloads}
    SourceHistory(settings.source_history_path).mark_videos_published(
        ["seen-1"],
        run_id="previous-run",
        upload_id="upload-1",
        published_at="2026-12-04T00:00:00+00:00",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    provider.client = FakeShortsClient()  # type: ignore[assignment]

    videos = provider.search_compilations(
        trend=Trend(
            id="trend-1",
            title="funny kids shorts",
            source="test",
            metadata={"source_language": "en"},
        ),
        limit=2,
    )

    assert [video.id for video in videos] == ["fresh-1"]
    assert videos[0].metadata["search_query"] == "funny kids shorts english"
    assert videos[0].metadata["source_language"] == "en"


def test_youtube_short_search_prefers_concrete_kids_funny_formats(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="kids_funny",
        source_history_path=tmp_path / "source_video_history.json",
        youtube_api_key="test-key",
        max_source_video_seconds=30,
        source_languages="en",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    provider.client = FakeKidsQualityClient()  # type: ignore[assignment]

    videos = provider.search_compilations(
        trend=Trend(
            id="trend-1",
            title="funny toddler pranks shorts",
            source="test",
            metadata={"source_language": "en"},
        ),
        limit=3,
    )

    assert [video.id for video in videos] == ["toddler-prank", "baby-reaction"]
    assert all(video.metadata["search_relevance_score"] >= 0.45 for video in videos)


def test_youtube_short_search_prefers_real_football_moments(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="football",
        source_history_path=tmp_path / "football_source_video_history.json",
        youtube_api_key="test-key",
        max_source_video_seconds=30,
        source_languages="en",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    fake_client = FakeFootballQualityClient()
    provider.client = fake_client  # type: ignore[assignment]

    videos = provider.search_compilations(
        trend=Trend(
            id="trend-1",
            title="crazy moments shorts",
            source="test",
            metadata={"source_language": "en"},
        ),
        limit=6,
    )

    assert [video.id for video in videos] == ["goal", "save"]
    assert all(video.metadata["search_relevance_score"] >= 0.45 for video in videos)
    assert fake_client.search_queries
    assert len(fake_client.search_queries) == 3
    assert fake_client.max_results == [36, 36, 36]
    assert fake_client.published_after_values == [None, None, None]
    assert all("football" in query.lower() for query in fake_client.search_queries)
    assert not any(
        "viral football moments" in query.lower()
        for query in fake_client.search_queries
    )


def test_youtube_short_search_prefers_real_cricket_moments(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="cricket",
        source_history_path=tmp_path / "cricket_source_video_history.json",
        youtube_api_key="test-key",
        max_source_video_seconds=30,
        source_languages="en",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    fake_client = FakeCricketQualityClient()
    provider.client = fake_client  # type: ignore[assignment]

    videos = provider.search_compilations(
        trend=Trend(
            id="trend-1",
            title="unreal catches shorts",
            source="test",
            metadata={"source_language": "en"},
        ),
        limit=6,
    )

    assert {video.id for video in videos} == {"catch", "six"}
    assert all(video.metadata["search_relevance_score"] >= 0.55 for video in videos)
    assert fake_client.search_queries
    assert len(fake_client.search_queries) == 3
    assert fake_client.published_after_values == [None, None, None]
    assert all("cricket" in query.lower() for query in fake_client.search_queries)
    assert not any(
        "viral cricket moments" in query.lower()
        for query in fake_client.search_queries
    )


def test_youtube_short_search_returns_empty_on_quota_limited_focused_domain(
    tmp_path,
) -> None:
    settings = Settings(
        _env_file=None,
        content_domain="football",
        source_history_path=tmp_path / "football_source_video_history.json",
        youtube_api_key="test-key",
        source_languages="en",
    )
    provider = YouTubeDataProvider(settings.youtube_api_key, settings)
    provider.client = FakeQuotaLimitedClient()  # type: ignore[assignment]

    videos = provider.search_compilations(
        trend=Trend(
            id="trend-1",
            title="best football volleys shorts",
            source="test",
            metadata={"source_language": "en"},
        ),
        limit=6,
    )

    assert videos == []


def test_youtube_api_error_includes_safe_google_reason() -> None:
    class ErrorResponse:
        status_code = 429

        def raise_for_status(self) -> None:
            raise requests.HTTPError(
                "429 Client Error: Too Many Requests for url: "
                "https://www.googleapis.com/youtube/v3/search?key=secret-key",
                response=self,
            )

        def json(self) -> dict[str, Any]:
            return {
                "error": {
                    "message": "Rate limit exceeded",
                    "errors": [{"reason": "rateLimitExceeded"}],
                }
            }

    class ErrorSession:
        def get(self, *args: Any, **kwargs: Any) -> ErrorResponse:
            return ErrorResponse()

    client = YouTubeApiClient("secret-key", session=ErrorSession())  # type: ignore[arg-type]

    try:
        client.search_videos(query="test", max_results=1)
    except YouTubeApiError as exc:
        message = str(exc)
    else:
        raise AssertionError("Expected YouTubeApiError")

    assert "rateLimitExceeded" in message
    assert "secret-key" not in message


def test_youtube_trend_provider_filters_generic_media_terms() -> None:
    provider = YouTubeTrendProvider(
        Settings(_env_file=None, max_trends=3),
        FakeYouTubeClient(compilation_hits=[{"id": {"videoId": "hit"}}]),  # type: ignore[arg-type]
    )

    ranked = provider._rank_candidates(
        [
            {
                "id": "popular-1",
                "snippet": {
                    "title": "Best upcoming movie trailer compilation funny moments",
                    "tags": ["trailer", "funny", "movie compilation"],
                },
                "statistics": {"viewCount": "5000000"},
            }
        ]
    )

    assert ranked == []
