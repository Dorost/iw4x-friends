// Ends the match when the web UI sets sv_tolobby 1 (End match): the scoreboard shows, then
// vote.gsc loads the next map, everyone stays connected. sv_tolobby 2 goes straight to the
// lobby instead (no scoreboard), where the web UI starts a match in a new mode.
// It also applies the cheat protected Fun dvars (fall damage), which the server ignores
// from server.cfg and rcon: the web UI saves a copy as sv_fun_<name>.
// And hardcore (scr_hardcore, sv_hardcorekillcam) and voice chat for everyone.
init()
{
	setDvar( "sv_tolobby", 0 );
	applyHardcore();
	level thread hardcoreKillcam();
	level thread keepDeadChat();
	level thread onConnect();
	level thread watchToLobby();
	level thread applyCheatDvars();
}

watchToLobby()
{
	level endon( "game_ended" );

	while ( !getDvarInt( "sv_tolobby" ) )
		wait 0.25;

	how = getDvarInt( "sv_tolobby" );
	setDvar( "sv_tolobby", 0 );
	if ( how == 2 )
		exitLevel( false );
	else
		maps\mp\gametypes\_gamelogic::forceEnd();
}

// re-checked every second: Save in the web UI changes them mid-match
applyCheatDvars()
{
	level endon( "game_ended" );

	names = strTok( "bg_fallDamageMinHeight bg_fallDamageMaxHeight", " " );
	for ( ;; )
	{
		foreach ( name in names )
		{
			// as a number: a string value reaches these float dvars as 0, which is out of range
			val = getDvarFloat( "sv_fun_" + name );
			if ( val >= 1 && getDvarFloat( name ) != val )
				setDvar( name, val );
		}
		wait 1;
	}
}

// The game reads g_hardcore when a match starts, after this. In hardcore it also turns the
// crosshair and the grenade icons off for everyone, and never on again by itself.
applyHardcore()
{
	setDvar( "g_hardcore", getDvarInt( "scr_hardcore" ) );
	if ( getDvarInt( "scr_hardcore" ) )
	{
		// g_hardcore alone leaves the health at 100 with regen
		setDvar( "scr_player_maxhealth", 30 );
		setDvar( "scr_player_healthregentime", 0 );
		return;
	}
	setDvar( "cg_drawTalk", 1 );
	setDvar( "cg_drawCrosshair", 1 );
	setDvar( "cg_drawCrosshairNames", 1 );
	setDvar( "cg_hudGrenadeIconMaxRangeFrag", 250 );
}

// hardcore keeps the killcam, unless sv_hardcorekillcam is 0
hardcoreKillcam()
{
	while ( !isDefined( level.killcam ) )
		wait 0.05;
	if ( level.hardcoreMode && getDvar( "sv_hardcorekillcam" ) == "0" )
		level.killcam = 0;
}

// in modes with one life (Search & Destroy) the game turns it off at the start of every round
keepDeadChat()
{
	level endon( "game_ended" );

	for ( ;; )
	{
		if ( !getDvarInt( "g_deadChat" ) )
			setDvar( "g_deadChat", 1 );
		wait 1;
	}
}

onConnect()
{
	for ( ;; )
	{
		level waittill( "connected", player );
		player thread clientSettings();
	}
}

// after the game's own (initClientDvars): it lets the dead hear only the dead in modes with one life
clientSettings()
{
	self endon( "disconnect" );

	wait 1;
	self setClientDvars( "ui_hud_hardcore", level.hardcoreMode,
						 "cg_deadChatWithDead", 0,
						 "cg_deadChatWithTeam", 1,
						 "cg_deadHearTeamLiving", 1,
						 "cg_deadHearAllLiving", 1,
						 "cg_everyonehearseveryone", 1 );
}
