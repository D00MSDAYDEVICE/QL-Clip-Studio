// qla_shots: writes every rocket, grenade and plasma ball of a Quake Live demo as it was launched, using UDT's custom parsing API (GPL v2, like qla_extract).
//   qla_shots demo.dm_91 shots.csv
// One row each: t (the snapshot it was first seen in), start (when the server says it began to fly), owner (client number), weapon, where it began, its speed in x, y, z.
// Build: g++ -O2 -Iinclude qla_shots.cpp <UDT sources> -o qla_shots
#include "uberdemotools.h"
#include <stdio.h>
#include <stdlib.h>
#include <vector>

static void CrashCb(const char* m) { fprintf(stderr, "UDT fatal: %s\n", m); exit(2); }

int main(int argc, char** argv) {
	if(argc != 3) { fprintf(stderr, "usage: qla_shots demo.dm_91 shots.csv\n"); return 1; }
	udtSetCrashHandler(&CrashCb);
	udtInitLibrary();
	FILE* f = fopen(argv[1], "rb");
	if(!f) { fprintf(stderr, "cannot open %s\n", argv[1]); return 1; }
	const u32 proto = udtGetProtocolByFilePath(argv[1]);
	s32 missile = -999;
	udtCuContext* cu = udtCuCreateContext();
	if(udtCuStartParsing(cu, proto) != udtErrorCode::None || udtGetIdMagicNumber(&missile, udtMagicNumberType::EntityType, udtEntityType::Missile, proto, udtMod::None) != udtErrorCode::None) {
		fprintf(stderr, "start failed\n"); return 1;
	}
	FILE* out = fopen(argv[2], "w");
	if(!out) { fprintf(stderr, "cannot write %s\n", argv[2]); return 1; }
	fprintf(out, "t,start,owner,weapon,x,y,z,dx,dy,dz\n");
	std::vector<u8> buf(ID_MAX_MSG_LENGTH);
	std::vector<int> since(4096, -1), here(4096, 0);      // when the missile with this entity number began to fly, and the last snapshot it was in
	udtCuMessageInput in; udtCuMessageOutput o; u32 cont = 0; int n = 0;
	const char* why = "early";                           // the file stops without the usual last message, as after a crash of the game
	for(;;) {
		if(fread(&in.MessageSequence, 4, 1, f) != 1 || fread(&in.BufferByteCount, 4, 1, f) != 1) break;
		if(in.MessageSequence == -1 && in.BufferByteCount == (u32)-1) { why = "whole"; break; }
		if(in.BufferByteCount > ID_MAX_MSG_LENGTH) { why = "damaged"; break; }
		if(fread(&buf[0], in.BufferByteCount, 1, f) != 1) break;
		in.Buffer = &buf[0];
		if(udtCuParseMessage(cu, &o, &cont, &in) != udtErrorCode::None) { why = "damaged"; break; }
		if(!cont) { why = "whole"; break; }
		const udtCuSnapshotMessage* s = o.IsGameState ? NULL : o.GameStateOrSnapshot.Snapshot;
		if(!s) continue;
		++n;
		for(u32 i = 0; i < s->EntityCount; ++i) {
			const idEntityStateBase* e = s->Entities[i];
			const int k = e->number & 4095;
			if(e->eType != missile) { here[k] = 0; continue; }
			const bool known = here[k] == n - 1 && n > 1;
			here[k] = n;
			// a grenade begins a new flight at every bounce: only the first one is a shot
			if(known && (since[k] == e->pos.trTime || e->weapon == 4)) continue;
			since[k] = e->pos.trTime;
			fprintf(out, "%d,%d,%d,%d,%.1f,%.1f,%.1f,%.1f,%.1f,%.1f\n", s->ServerTimeMs, e->pos.trTime, e->otherEntityNum, e->weapon,
				e->pos.trBase[0], e->pos.trBase[1], e->pos.trBase[2], e->pos.trDelta[0], e->pos.trDelta[1], e->pos.trDelta[2]);
		}
	}
	fprintf(out, "end,%s,%d\n", why, n);                   // without this line the file is not complete
	fclose(out);
	fclose(f);
	udtShutDownLibrary();
	return 0;
}
