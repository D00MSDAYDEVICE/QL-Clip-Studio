// qla_extract: dumps per-snapshot data from a Quake Live demo using UDT's custom parsing API.
// Output (in outdir): meta.txt, pov.csv (player state per snapshot), ents.csv (player entities per snapshot),
// events.csv (entity + playerstate events), cmds.txt (server commands).
#include "uberdemotools.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <string>
#include <vector>

static void MsgCb(s32 lvl, const char* m) { if(lvl >= 2) fprintf(stderr, "UDT: %s\n", m); }
static void CrashCb(const char* m) { fprintf(stderr, "UDT fatal: %s\n", m); exit(2); }

static s32 IdNum(u32 type, s32 udtNum, u32 proto) {
	s32 id = -999;
	if(udtGetIdMagicNumber(&id, type, udtNum, proto, udtMod::None) != udtErrorCode::None) return -999;
	return id;
}

// Cut mode: qla_extract --cut demo.dm_91 cuts.txt   (each line: start_ms end_ms output_path)
static int CutMode(const char* demo, const char* listPath) {
	FILE* lf = fopen(listPath, "r");
	if(!lf) { fprintf(stderr, "cannot open %s\n", listPath); return 1; }
	std::vector<udtCut> cuts; std::vector<std::string> paths;
	int a, b; char buf[4096];
	while(fscanf(lf, "%d %d %4095[^\n]", &a, &b, buf) == 3) {
		udtCut c; memset(&c, 0, sizeof(c)); c.StartTimeMs = a; c.EndTimeMs = b; c.GameStateIndex = 0;
		cuts.push_back(c); paths.push_back(buf);
	}
	fclose(lf);
	if(cuts.empty()) return 0;
	for(size_t i = 0; i < cuts.size(); ++i) cuts[i].FilePath = paths[i].c_str();
	udtParserContext* ctx = udtCreateContext();
	udtCutByTimeArg arg; memset(&arg, 0, sizeof(arg)); arg.Cuts = &cuts[0]; arg.CutCount = (u32)cuts.size();
	udtParseArg info; memset(&info, 0, sizeof(info)); info.MessageCb = &MsgCb;
	const s32 err = udtCutDemoFileByTime(ctx, &info, &arg, demo);
	udtDestroyContext(ctx);
	if(err != udtErrorCode::None) { fprintf(stderr, "cut failed: %s\n", udtGetErrorCodeString(err)); return 1; }
	printf("cut %u clips\n", (unsigned)cuts.size());
	return 0;
}

int main(int argc, char** argv) {
	if(argc == 4 && strcmp(argv[1], "--cut") == 0) {
		udtSetCrashHandler(&CrashCb); udtInitLibrary();
		const int r = CutMode(argv[2], argv[3]);
		udtShutDownLibrary();
		return r;
	}
	// --meta: header only (config strings: map, mode, players), for quick passes over already-analyzed demos
	const bool metaOnly = (argc == 4 && strcmp(argv[1], "--meta") == 0);
	if(metaOnly) { argv++; argc--; }
	if(argc < 3) { fprintf(stderr, "usage: qla_extract [--meta] demo.dm_91 outdir\n"); return 1; }
	const char* path = argv[1];
	std::string out = argv[2];
	udtSetCrashHandler(&CrashCb);
	udtInitLibrary();
	FILE* f = fopen(path, "rb");
	if(!f) { fprintf(stderr, "cannot open %s\n", path); return 1; }
	const u32 proto = udtGetProtocolByFilePath(path);
	udtCuContext* cu = udtCuCreateContext();
	udtCuSetMessageCallback(cu, &MsgCb);
	if(udtCuStartParsing(cu, proto) != udtErrorCode::None) { fprintf(stderr, "start failed\n"); return 1; }

	FILE* meta = fopen((out + "/meta.txt").c_str(), "w");
	FILE* pov = fopen((out + "/pov.csv").c_str(), "w");
	FILE* ents = fopen((out + "/ents.csv").c_str(), "w");
	FILE* evs = fopen((out + "/events.csv").c_str(), "w");
	FILE* cmds = fopen((out + "/cmds.txt").c_str(), "w");

	const s32 etPlayer = IdNum(udtMagicNumberType::EntityType, udtEntityType::Player, proto);
	const s32 etEvent = IdNum(udtMagicNumberType::EntityType, udtEntityType::Event, proto);
	fprintf(meta, "protocol=%u\nET_PLAYER=%d\nET_EVENTS=%d\n", proto, etPlayer, etEvent);
	const char* evNames[] = {"Obituary","WeaponFired","ItemPickup","GlobalItemPickup","GlobalSound","GlobalTeamSound","ItemRespawn","ItemPop","PlayerTeleportIn","PlayerTeleportOut","BulletHitFlesh","BulletHitWall","MissileHit","MissileMiss","MissileMissMetal","RailTrail"};
	for(int i = 0; i < 16; ++i) fprintf(meta, "EV_%s=%d\n", evNames[i], IdNum(udtMagicNumberType::EntityEvent, i, proto));
	const char* wNames[] = {"Gauntlet","MG","SG","GL","RL","PG","RG","LG"};
	for(int i = 0; i < 8; ++i) fprintf(meta, "WP_%s=%d\n", wNames[i], IdNum(udtMagicNumberType::Weapon, i, proto));
	const char* pNames[] = {"FlagCaptures","Score","DamageGiven","Rank","Team","SpawnCount","LastAttacker","LastTargetHealthAndArmor","Deaths","Impressives","Excellents","Defends","Assists","Humiliations"};
	for(int i = 0; i < 14; ++i) fprintf(meta, "PERS_%s=%d\n", pNames[i], IdNum(udtMagicNumberType::PersStatsIndex, i, proto));
	const char* modNames[] = {"shotgun","gauntlet","machinegun","grenade","grenade_splash","rocket","rocket_splash","plasma","plasma_splash","railgun","lightning","bfg","bfg_splash"};
	for(int i = 0; i < 13; ++i) fprintf(meta, "MOD_%s=%d\n", modNames[i], IdNum(udtMagicNumberType::MeanOfDeath, i, proto));
	fprintf(meta, "CS_FirstPlayer=%d\nCS_LevelStartTime=%d\nCS_WarmUpEndTime=%d\n",
		IdNum(udtMagicNumberType::ConfigStringIndex, udtConfigStringIndex::FirstPlayer, proto),
		IdNum(udtMagicNumberType::ConfigStringIndex, udtConfigStringIndex::LevelStartTime, proto),
		IdNum(udtMagicNumberType::ConfigStringIndex, udtConfigStringIndex::WarmUpEndTime, proto));
	fprintf(meta, "EF_FIRING=%d\nEF_DEAD=%d\nEF_TELEPORT=%d\n",
		IdNum(udtMagicNumberType::EntityFlag, udtEntityFlag::Firing, proto),
		IdNum(udtMagicNumberType::EntityFlag, udtEntityFlag::Dead, proto),
		IdNum(udtMagicNumberType::EntityFlag, udtEntityFlag::TeleportBit, proto));

	fprintf(pov, "gs,t,cmdTime,client,pm_type,pm_flags,ox,oy,oz,vx,vy,vz,pitch,yaw,roll,weapon,wstate,wtime,eflags,health,armor,viewheight,evseq,ev0,ev1,ep0,ep1,ext_ev,ext_parm");
	for(int i = 0; i < 16; ++i) fprintf(pov, ",pers%d", i);
	fprintf(pov, ",dmgEvent,dmgCount,movementDir,groundEntPS,pm_time,jumppad\n");  /* v0.18.13: appended columns only */
	fprintf(ents, "gs,t,num,changed,trType,trTime,x,y,z,dx,dy,dz,pitch,yaw,roll,weapon,eflags,event,eventParm,legs,torso,groundEnt,moveDir,solid\n");  /* v0.18.13: appended columns only */
	fprintf(evs, "gs,t,num,eType,event,eventParm,ox,oy,oz,o2x,o2y,o2z,other,other2,clientNum,weapon,generic1\n");

	std::vector<u8> buf(ID_MAX_MSG_LENGTH);
	udtCuMessageInput in; udtCuMessageOutput o; u32 cont = 0;
	int gs = -1; long snaps = 0; s32 lastT = 0;
	for(;;) {
		if(fread(&in.MessageSequence, 4, 1, f) != 1) break;
		if(fread(&in.BufferByteCount, 4, 1, f) != 1) break;
		if(in.MessageSequence == -1 && in.BufferByteCount == (u32)-1) break;
		if(in.BufferByteCount > ID_MAX_MSG_LENGTH) { fprintf(stderr, "corrupt\n"); break; }
		if(fread(&buf[0], in.BufferByteCount, 1, f) != 1) break;
		in.Buffer = &buf[0];
		if(udtCuParseMessage(cu, &o, &cont, &in) != udtErrorCode::None) { fprintf(stderr, "parse err\n"); break; }
		if(!cont) break;
		if(!o.IsGameState && o.GameStateOrSnapshot.Snapshot) lastT = o.GameStateOrSnapshot.Snapshot->ServerTimeMs;
		for(u32 c = 0; c < o.CommandCount; ++c) {
			if(o.Commands[c].CommandString) fprintf(cmds, "%d\t%d\t%s\n", gs, lastT, o.Commands[c].CommandString);
		}
		if(o.IsGameState) {
			++gs;
			fprintf(meta, "gamestate %d client=%d\n", gs, o.GameStateOrSnapshot.GameState->ClientNumber);
			for(u32 i = 0; i < 1024; ++i) {
				udtCuConfigString cs;
				if(udtCuGetConfigString(cu, &cs, i) == udtErrorCode::None && cs.ConfigString && cs.ConfigStringLength)
					fprintf(meta, "cs %u %s\n", i, cs.ConfigString);
			}
			if(metaOnly) break;
			continue;
		}
		const udtCuSnapshotMessage* s = o.GameStateOrSnapshot.Snapshot;
		if(!s) continue;
		++snaps;
		const idPlayerStateBase* p = s->PlayerState;
		const s32 t = s->ServerTimeMs;
		fprintf(pov, "%d,%d,%d,%d,%d,%d,%.3f,%.3f,%.3f,%.1f,%.1f,%.1f,%.4f,%.4f,%.4f,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d",
			gs, t, p->commandTime, p->clientNum, p->pm_type, p->pm_flags,
			p->origin[0], p->origin[1], p->origin[2], p->velocity[0], p->velocity[1], p->velocity[2],
			p->viewangles[0], p->viewangles[1], p->viewangles[2], p->weapon, p->weaponstate, p->weaponTime, p->eFlags,
			p->stats[0], p->stats[3], p->viewheight, p->eventSequence, p->events[0], p->events[1], p->eventParms[0], p->eventParms[1],
			p->externalEvent, p->externalEventParm);
		for(int i = 0; i < 16; ++i) fprintf(pov, ",%d", p->persistant[i]);
		fprintf(pov, ",%d,%d,%d,%d,%d,%d\n", p->damageEvent, p->damageCount, p->movementDir, p->groundEntityNum, p->pm_time, p->jumppad_ent);

		// Mark which entities changed this snapshot.
		std::vector<int> changed(4096, 0);
		for(u32 i = 0; i < s->ChangedEntityCount; ++i) changed[s->ChangedEntities[i]->number & 4095] = 1;
		for(u32 i = 0; i < s->EntityCount; ++i) {
			const idEntityStateBase* e = s->Entities[i];
			if(e->eType == etPlayer) {
				fprintf(ents, "%d,%d,%d,%d,%d,%d,%.2f,%.2f,%.2f,%.1f,%.1f,%.1f,%.3f,%.3f,%.3f,%d,%d,%d,%d,%d,%d,%d,%d,%d\n",
					gs, t, e->number, changed[e->number & 4095], (int)e->pos.trType, e->pos.trTime,
					e->pos.trBase[0], e->pos.trBase[1], e->pos.trBase[2], e->pos.trDelta[0], e->pos.trDelta[1], e->pos.trDelta[2],
					e->apos.trBase[0], e->apos.trBase[1], e->apos.trBase[2], e->weapon, e->eFlags, e->event, e->eventParm,
					e->legsAnim, e->torsoAnim, e->groundEntityNum, (int)e->angles2[1], e->solid);
			}
			if(e->eType >= etEvent && changed[e->number & 4095]) {
				fprintf(evs, "%d,%d,%d,%d,%d,%d,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,%d,%d,%d,%d,%d\n",
					gs, t, e->number, e->eType, e->event, e->eventParm,
					e->pos.trBase[0], e->pos.trBase[1], e->pos.trBase[2], e->origin2[0], e->origin2[1], e->origin2[2],
					e->otherEntityNum, e->otherEntityNum2, e->clientNum, e->weapon, e->generic1);
			}
		}
	}
	fprintf(meta, "snapshots=%ld\n", snaps);
	fclose(meta); fclose(pov); fclose(ents); fclose(evs); fclose(cmds); fclose(f);
	udtCuDestroyContext(cu);
	udtShutDownLibrary();
	printf("%s: %ld snapshots\n", path, snaps);
	return 0;
}
