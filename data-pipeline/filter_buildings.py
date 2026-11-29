from pathlib import Path
import json
from typing import Dict, Any

from job_summary import write_building_exclusions


class BuildingDataFilter:
    def __init__(self):
        self.data_dir = Path(__file__).parent / "data"
        self.input_file = self.data_dir / "buildings_derived.json"
        self.output_file = self.data_dir / "buildings_filtered.json"
        self.excluded_buildings = {
            "Temple Hoyne Buell Hall",
            "Krannert Center for Perf Arts",
            "Smith Memorial Hall",
            "1010 W Nevada",
            "Vet Med Basic Sciences Bldg",
            "Veterinary Teaching Hospital",
            "Grad Sch of Lib & Info Science",
            "Chemistry Annex",
            "Allen Residence Hall",
            "Ceramics Building",
            # Off-campus address occasionally returned by Course Explorer.
            "200 S Wacker",
        }
        # inclusive
        self.min_rooms = 5

    def load_data(self) -> Dict[str, Any]:
        with open(self.input_file, "r") as f:
            return json.load(f)

    def save_data(self, data: Dict[str, Any]) -> None:
        with open(self.output_file, "w") as f:
            json.dump(data, f, indent=2)

    def filter_buildings(self, data: Dict[str, Any]) -> Dict[str, Any]:
        filtered_data = {"last_updated": data["last_updated"], "buildings": {}}
        exclusions = []

        for building, building_data in data["buildings"].items():
            room_count = len(building_data["rooms"])
            print(f"Building: {building}, Number of rooms: {room_count}")
            reasons = []
            if building in self.excluded_buildings:
                reasons.append("On the building exclusion list")
            if room_count < self.min_rooms:
                reasons.append(f"Below the {self.min_rooms}-room minimum (found {room_count})")
            if reasons:
                exclusions.append((building, ". ".join(reasons), building_data))
            else:
                filtered_data["buildings"][building] = building_data
                print(f"Added {building} to filtered data")

        write_building_exclusions("course-filter", "Building filter exclusions", exclusions)
        return filtered_data

    def process(self) -> None:
        data = self.load_data()

        filtered_data = self.filter_buildings(data)

        self.save_data(filtered_data)

        print(f"\nTotal buildings in filtered file: {len(filtered_data['buildings'])}")


def main():
    filter_processor = BuildingDataFilter()
    filter_processor.process()


if __name__ == "__main__":
    main()
