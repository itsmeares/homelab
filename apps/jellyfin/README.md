# Jellyfin

The theme and home page of my Jellyfin.

| File | Where it goes |
| --- | --- |
| [`theme.css`](theme.css) | Dashboard, Branding, Custom CSS. Loads [Abyss](https://github.com/AumGupta/abyss-jellyfin) and adds a few fixes |
| [`scripts`](scripts) | The JavaScript Injector plugin, in number order |
| [`smartlists`](smartlists) | The SmartLists plugin, one collection for each file |

## Home page

| Row | Comes from |
| --- | --- |
| Top Rated Movies, Top Rated TV Shows, Currently Airing, Recent Releases | SmartLists |
| Leaving Soon | Media Cleaner |
| Streaming Services, Studios | `4-home-hubs.js` |
| The large banner | Media Bar Enhanced |

The scripts find the collections in the first two rows of this table by name. If you rename one, its row disappears from the home page.

Leave Abyss Spotlight and its section reordering off, because Media Bar Enhanced and the scripts already control the home page.

## Leaving Soon

> [!WARNING]
> Media Cleaner deletes files. A film or show with the tag `leaving-soon` is removed after 14 days, and a show goes as a whole. The cleanup runs every day, and the installed version doesn't seem to check if someone is watching.

I add the tag by hand. The poster shows how many days are left. Deleting a show doesn't always stop Sonarr from getting new episodes, so check it there too.

## Other plugins

Fanart, Intro Skipper, Jellyfin Enhanced, [JellyChat](https://github.com/itsmeares/jellychat), NotifySync, Seasonals, TMDb Box Sets and Trakt.

`4-home-hubs.js` uses parts of StudioHubs. See the [notices](THIRD_PARTY_NOTICES.md).
