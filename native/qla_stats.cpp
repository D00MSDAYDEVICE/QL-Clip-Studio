// qla_stats: writes what a Quake Live demo says about the score, using UDT's custom parsing API (GPL v2, like qla_extract).
//   qla_stats demo.dm_91 out.txt
// One line each, tab between the parts:
//   g client                 a new beginning (gamestate), and who recorded
//   s index text             a config string of the server at that beginning
//   c time text              a server command that is about the match, a player or a score
//   h time text              a line of the chat, with who wrote it
//   k time attacker target how     a kill, as the server announced it to everybody
//   p time client            whose eyes the recording shows from here on
//   a time client state hits ammo...   what the one whose eyes it shows has hit so far, and the ammunition for weapon 1 to 14, when one of these changed. state: 0 when alive
//   end how pictures last    without this line the file is not complete
// Build: g++ -O2 -Iinclude qla_stats.cpp <UDT sources> -o qla_stats
#include "uberdemotools.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>
#ifdef _WIN32
#include <windows.h>
#include <shellapi.h>
#endif

static void CrashCb(const char* m) { fprintf(stderr, "UDT fatal: %s\n", m); exit(2); }

static bool Wanted(int i) { return (i >= 0 && i <= 15) || (i >= 529 && i < 593) || (i >= 659 && i <= 670); }

static bool About(const udtCuCommandMessage& c) {
	if(c.IsConfigString) return Wanted(c.ConfigStringIndex);
	const char* s = c.CommandString;
	size_t n = 0;
	while(s[n] && s[n] != ' ') ++n;
	if(n > 40) return false;
	char w[48]; memcpy(w, s, n); w[n] = 0;
	return strstr(w, "score") || strstr(w, "stats") || !strcmp(w, "acc") || !strcmp(w, "map_restart") || (!strcmp(w, "print") && (strstr(s, "forfeit") || strstr(s, "Forfeit") || strstr(s, "abort")));
}

static bool Chat(const char* s) { return s && (!strncmp(s, "chat ", 5) || !strncmp(s, "tchat ", 6)); }

static void Line(FILE* o, const char* s) { for(; *s; ++s) fputc(*s == '\n' || *s == '\r' || *s == '\t' ? ' ' : *s, o); fputc('\n', o); }

// Names of demos may hold any letter, which the plain fopen of Windows cannot open.
static FILE* Open(char** argv, int i, bool write) {
#ifdef _WIN32
	int n = 0;
	wchar_t** w = CommandLineToArgvW(GetCommandLineW(), &n);
	return w && i < n ? _wfopen(w[i], write ? L"wb" : L"rb") : NULL;
#else
	return fopen(argv[i], write ? "wb" : "rb");
#endif
}

int main(int argc, char** argv) {
	if(argc != 3) { fprintf(stderr, "usage: qla_stats demo.dm_91 out.txt\n"); return 1; }
	udtSetCrashHandler(&CrashCb);
	udtInitLibrary();
	FILE* f = Open(argv, 1, false);
	if(!f) { fprintf(stderr, "cannot open %s\n", argv[1]); return 1; }
	const u32 proto = udtGetProtocolByFilePath(argv[1]);
	s32 event = -999, obituary = -999;
	udtCuContext* cu = udtCuCreateContext();
	if(udtCuStartParsing(cu, proto) != udtErrorCode::None || udtGetIdMagicNumber(&event, udtMagicNumberType::EntityType, udtEntityType::Event, proto, udtMod::None) != udtErrorCode::None
	   || udtGetIdMagicNumber(&obituary, udtMagicNumberType::EntityEvent, udtEntityEvent::Obituary, proto, udtMod::None) != udtErrorCode::None) { fprintf(stderr, "start failed\n"); return 1; }
	FILE* out = Open(argv, 2, true);
	if(!out) { fprintf(stderr, "cannot write %s\n", argv[2]); return 1; }
	std::vector<u8> buf(ID_MAX_MSG_LENGTH);
	std::vector<int> changed(4096, 0);                   // the last picture in which something about this entity was new
	udtCuMessageInput in; udtCuMessageOutput o; u32 cont = 0; int n = 0, pov = -1; s32 t = 0;
	const char* why = "early";
	int own[17] = { -1 };
	for(;;) {
		if(fread(&in.MessageSequence, 4, 1, f) != 1 || fread(&in.BufferByteCount, 4, 1, f) != 1) break;
		if(in.MessageSequence == -1 && in.BufferByteCount == (u32)-1) { why = "whole"; break; }
		if(in.BufferByteCount > ID_MAX_MSG_LENGTH) { why = "damaged"; break; }
		if(fread(&buf[0], in.BufferByteCount, 1, f) != 1) break;
		in.Buffer = &buf[0];
		if(udtCuParseMessage(cu, &o, &cont, &in) != udtErrorCode::None) { why = "damaged"; break; }
		if(!cont) { why = "whole"; break; }
		const udtCuSnapshotMessage* s = o.IsGameState ? NULL : o.GameStateOrSnapshot.Snapshot;
		if(s) t = s->ServerTimeMs;
		if(o.IsGameState) {
			fprintf(out, "g\t%d\n", o.GameStateOrSnapshot.GameState->ClientNumber);
			for(u32 i = 0; i < 1024; ++i) {
				udtCuConfigString cs;
				if(Wanted((int)i) && udtCuGetConfigString(cu, &cs, i) == udtErrorCode::None && cs.ConfigString && cs.ConfigStringLength) { fprintf(out, "s\t%u\t", i); Line(out, cs.ConfigString); }
			}
		}
		for(u32 c = 0; c < o.CommandCount; ++c)
			if(!o.Commands[c].IsConfigString && Chat(o.Commands[c].CommandString)) { fprintf(out, "h\t%d\t", t); Line(out, o.Commands[c].CommandString); }
			else if(o.Commands[c].CommandString && About(o.Commands[c])) { fprintf(out, "c\t%d\t", t); Line(out, o.Commands[c].CommandString); }
		if(!s) continue;
		++n;
		if(s->PlayerState && s->PlayerState->clientNum != pov) { pov = s->PlayerState->clientNum; fprintf(out, "p\t%d\t%d\n", t, pov); }
		if(s->PlayerState) {
			const idPlayerStateBase* q = s->PlayerState;
			int now[17] = { q->clientNum, q->pm_type, q->persistant[1] };
			for(int i = 1; i <= 14; ++i) now[2 + i] = (s16)q->ammo[i];       // 65535 is -1: no end of it
			if(memcmp(own, now, sizeof(own))) {
				memcpy(own, now, sizeof(own));
				fprintf(out, "a\t%d", t);
				for(int i = 0; i < 17; ++i) fprintf(out, "\t%d", now[i]);
				fputc('\n', out);
			}
		}
		for(u32 i = 0; i < s->ChangedEntityCount; ++i) changed[s->ChangedEntities[i]->number & 4095] = n;
		for(u32 i = 0; i < s->EntityCount; ++i) {
			const idEntityStateBase* e = s->Entities[i];
			if(e->eType < event || (e->event & ~0x300) != obituary || changed[e->number & 4095] != n) continue;
			fprintf(out, "k\t%d\t%d\t%d\t%d\n", t, e->otherEntityNum2, e->otherEntityNum, e->eventParm);
		}
	}
	fprintf(out, "end\t%s\t%d\t%d\n", why, n, t);
	fclose(out);
	fclose(f);
	udtShutDownLibrary();
	return 0;
}
