"""Explore each vehicle's view of a shared two-lane road in Pygame."""

from dataclasses import dataclass
from math import hypot

import pygame

from road_scenarios import SCENARIOS


VEHICLE_IDS = ("VEHICLE_01", "VEHICLE_02", "VEHICLE_03")
SLOW_VEHICLE_ID = "SLOW_VEHICLE_01"
SIGHT_RADIUS_M = 30.0
CREST_X_M = 35.0
ROAD_LENGTH_M = 125.0
ROAD_WIDTH_M = 8.0
END_TIME_S = 6.0

BACKGROUND = "#0D1524"
PANEL = "#141F31"
ROAD = "#28374A"
TEXT = "#F1F5F9"
MUTED = "#A7B9CE"
VISIBLE = "#6DE3BE"
SLOW_VEHICLE_COLOR = "#FFBE64"
CREST_COLOR = "#BEA6FC"
VEHICLE_COLOR = "#73A9FC"


@dataclass
class RoadEntity:
    entity_id: str
    x: float
    y: float
    vx: float
    vy: float = 0.0
    heading: int = 1
    entity_type: str = "moving_vehicle"
    acceleration: float = 0.0
    brake_active: bool = False


class SharedRoadEnvironment:
    def __init__(self, scenario="slow"):
        self.scenario = SCENARIOS[scenario]
        self.reset()

    def reset(self):
        self.time = 0.0
        self.crest_enabled = True
        scenario = self.scenario
        entities = (
            RoadEntity(VEHICLE_IDS[0], 0.0, 6.0, 10.0),
            RoadEntity(VEHICLE_IDS[1], 45.0, 2.0, 10.0),
            RoadEntity(VEHICLE_IDS[2], 20.0, 2.0, 10.0),
            RoadEntity(scenario.target_id, scenario.x, scenario.y, scenario.vx, scenario.vy,
                       entity_type=scenario.entity_type),
        )
        self.entities = {entity.entity_id: entity for entity in entities}

    def step(self, dt):
        if dt < 0:
            raise ValueError("Simulation steps must have a nonnegative duration")
        for entity in self.entities.values():
            entity.x += entity.vx * dt
            entity.y += entity.vy * dt
        self.time += dt
        if self.scenario.brake_at_s is not None:
            self.apply_scheduled_braking()

    def apply_scheduled_braking(self):
        scenario = self.scenario
        target = self.entities[scenario.target_id]
        if self.time < scenario.brake_at_s:
            return
        elapsed = self.time - scenario.brake_at_s
        braking_duration = min(elapsed, scenario.vx / scenario.deceleration_mps2)
        target.x = scenario.x + scenario.vx * (scenario.brake_at_s + braking_duration)
        target.x -= 0.5 * scenario.deceleration_mps2 * braking_duration ** 2
        target.vx = max(0.0, scenario.vx - scenario.deceleration_mps2 * elapsed)
        target.brake_active = target.vx > 0
        target.acceleration = -scenario.deceleration_mps2 if target.brake_active else 0.0

    def get_local_observations(self, vehicle_id, sight_radius=SIGHT_RADIUS_M):
        observer = self.entities[vehicle_id]
        observations = []
        for target in self.entities.values():
            dx = target.x - observer.x
            dy = target.y - observer.y
            if observer.heading * dx <= 0 or hypot(dx, dy) > sight_radius:
                continue
            if self.crest_enabled and min(observer.x, target.x) < CREST_X_M <= max(observer.x, target.x):
                continue

            observations.append({
                "entity_id": target.entity_id,
                "entity_type": target.entity_type,
                "x": target.x,
                "y": target.y,
                "speed": hypot(target.vx, target.vy),
                "lateral_speed_mps": target.vy,
                "acceleration_mps2": target.acceleration,
                "brake_active": target.brake_active,
                "timestamp": self.time,
            })
        return observations


def draw_text(screen, font, text, position, color=TEXT):
    screen.blit(font.render(text, True, color), position)


def road_point(road, x, y):
    return (
        round(road.left + 24 + x / ROAD_LENGTH_M * (road.width - 48)),
        round(road.top + y / ROAD_WIDTH_M * road.height),
    )


def entity_label(entity_id):
    return {
        SLOW_VEHICLE_ID: "Slow vehicle", "BRAKING_VEHICLE_01": "Lead vehicle",
        "STOPPED_VEHICLE_01": "Stopped vehicle", "PEDESTRIAN_01": "Pedestrian", "POTHOLE_01": "Pothole",
    }.get(entity_id, entity_id)


def draw_scene(screen, fonts, world, selected_id, playing):
    title, body, small = fonts
    screen.fill(BACKGROUND)
    draw_text(screen, title, world.scenario.label, (36, 24))
    draw_text(screen, body, f"Viewing from {selected_id}", (36, 78), MUTED)

    time_label = f"{world.time:0.1f} s  /  {'Running' if playing else 'Paused'}"
    draw_text(screen, body, time_label, (screen.get_width() - 36 - body.size(time_label)[0], 42), VISIBLE)

    road = pygame.Rect(36, 140, 968, 208)
    pygame.draw.rect(screen, ROAD, road, border_radius=12)
    pygame.draw.line(screen, MUTED, (road.left, road.top), (road.right, road.top), 2)
    pygame.draw.line(screen, MUTED, (road.left, road.bottom), (road.right, road.bottom), 2)
    for x in range(road.left + 12, road.right - 20, 44):
        pygame.draw.line(screen, MUTED, (x, road.centery), (x + 24, road.centery), 2)

    if world.crest_enabled:
        crest_x, _ = road_point(road, CREST_X_M, 0)
        pygame.draw.rect(screen, "#473D62", (crest_x - 5, road.top + 2, 10, road.height - 4))
        pygame.draw.line(screen, CREST_COLOR, (crest_x, road.top + 2), (crest_x, road.bottom - 2), 2)
        draw_text(screen, small, "Crest", (crest_x - 18, road.bottom + 9), CREST_COLOR)

    view = world.get_local_observations(selected_id)
    visible_ids = {record["entity_id"] for record in view}
    observer = world.entities[selected_id]
    observer_point = road_point(road, observer.x, observer.y)
    for target in view:
        point = road_point(road, target["x"], target["y"])
        pygame.draw.line(screen, VISIBLE, observer_point, point, 2)

    for entity in world.entities.values():
        x, y = road_point(road, entity.x, entity.y)
        vehicle = pygame.Rect(x - 16, y - 10, 32, 20)
        color = SLOW_VEHICLE_COLOR if entity.entity_id == world.scenario.target_id else VEHICLE_COLOR
        if entity.entity_type == "moving_vehicle":
            pygame.draw.rect(screen, color, vehicle, border_radius=6)
            pygame.draw.rect(screen, BACKGROUND, (x + 4, y - 7, 7, 14), border_radius=2)
        else:
            pygame.draw.ellipse(screen, color, vehicle.inflate(-12, -6))
        if entity.entity_id == selected_id or entity.entity_id in visible_ids:
            pygame.draw.rect(screen, VISIBLE, vehicle.inflate(10, 10), width=2, border_radius=9)
        label = entity_label(entity.entity_id)
        label_x = max(road.left, min(x - small.size(label)[0] // 2, road.right - small.size(label)[0]))
        draw_text(screen, small, label, (label_x, y - 36))
        if entity.brake_active:
            draw_text(screen, small, f"Brake {entity.acceleration:g} m/s²", (label_x, y + 15), SLOW_VEHICLE_COLOR)

    for index, vehicle_id in enumerate(VEHICLE_IDS):
        card = pygame.Rect(36 + index * 327, 395, 314, 105)
        pygame.draw.rect(screen, PANEL, card, border_radius=12)
        if vehicle_id == selected_id:
            pygame.draw.rect(screen, VISIBLE, card, width=2, border_radius=12)
        draw_text(screen, body, vehicle_id, (card.x + 14, card.y + 12))
        speed = f"{world.entities[vehicle_id].vx:g} m/s"
        draw_text(screen, small, speed, (card.right - 14 - small.size(speed)[0], card.y + 16), MUTED)
        draw_text(screen, small, "Visible vehicles", (card.x + 14, card.y + 43), MUTED)
        names = [entity_label(row["entity_id"]) for row in world.get_local_observations(vehicle_id)]
        draw_text(screen, small, ", ".join(names) or "None", (card.x + 14, card.y + 69), VISIBLE)

    crest_state = "on" if world.crest_enabled else "off"
    controls = f"Space  Play / Pause     1–3  Change view     C  Crest {crest_state}     R  Reset     Esc  Close"
    draw_text(screen, small, controls, (36, 533), MUTED)


def run_viewer(network=None, scenario="slow"):
    pygame.display.init()
    pygame.font.init()
    try:
        window_height = 574 if network is None else 785
        screen = pygame.display.set_mode((1040, window_height))
        pygame.display.set_caption("V2V-AI Shared Road")
        family = "Inter,Segoe UI,DejaVu Sans"
        fonts = (pygame.font.SysFont(family, 39, bold=True), pygame.font.SysFont(family, 20), pygame.font.SysFont(family, 16))
        clock = pygame.time.Clock()
        world = SharedRoadEnvironment(scenario)
        selected_id = VEHICLE_IDS[0]
        view_keys = dict(zip((pygame.K_1, pygame.K_2, pygame.K_3), VEHICLE_IDS))
        scenario_keys = dict(zip((pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4, pygame.K_F5, pygame.K_F6), SCENARIOS))
        playing = False

        while True:
            dt = min(clock.tick(60) / 1000, 0.1)
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    return
                if event.type != pygame.KEYDOWN:
                    continue
                if event.key == pygame.K_ESCAPE:
                    return
                if event.key == pygame.K_SPACE and world.time < END_TIME_S:
                    playing = not playing
                elif event.key in view_keys:
                    selected_id = view_keys[event.key]
                elif event.key == pygame.K_c:
                    world.crest_enabled = not world.crest_enabled
                elif network is not None and event.key in scenario_keys:
                    world = SharedRoadEnvironment(scenario_keys[event.key])
                    playing = False
                    network.reset()
                elif network is not None and event.key == pygame.K_v:
                    network.v2v = not network.v2v
                    world.reset()
                    playing = False
                    network.reset()
                elif event.key == pygame.K_r:
                    world.reset()
                    playing = False
                    if network is not None:
                        network.reset()

            if playing:
                world.step(min(dt, END_TIME_S - world.time))
                if world.time >= END_TIME_S:
                    playing = False

            draw_scene(screen, fonts, world, selected_id, playing)
            if network is not None:
                network.update(world)
                network.draw(screen, fonts)
                draw_text(screen, fonts[2], "F1 Slow   F2 Braking   F3 Stopped   F4 Crossing   F5 Roadside   F6 Pothole   V Toggle V2V",
                          (36, 750), MUTED)
            pygame.display.flip()
    finally:
        pygame.quit()


if __name__ == "__main__":
    run_viewer()
